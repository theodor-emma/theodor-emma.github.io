from fastapi import Depends, FastAPI, Header, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from datetime import datetime, timezone
from typing import Annotated, Optional, List
from contextlib import asynccontextmanager
from dotenv import load_dotenv
import logging
import os
import pathlib
import secrets

from invite_model import (
    DIETS,
    LANGUAGES,
    MAX_EXTRA_GUESTS,
    MAX_GUESTS,
    MAX_EMAIL_LEN,
    MAX_HISTORY,
    MAX_LABEL_LEN,
    MAX_NAME_LEN,
    MAX_NAMED_GUESTS,
    MAX_NOTES_BYTES,
    MAX_NOTES_LEN,
    MAX_RSVP_TEXT_LEN,
    admin_history,
    admin_invite,
    canonical_key,
    clean_email,
    clean_key,
    invite_changes,
    new_guest,
    new_invite,
    normalize_invite,
    public_invite,
    responded,
)

from audit import AuditLog
from backup import PeriodicDumper
from rate_limit import CodeLimiter, FailureLimiter

load_dotenv()

ADMIN_SECRET = os.getenv("ADMIN_SECRET", "")
if not ADMIN_SECRET:
    raise RuntimeError("ADMIN_SECRET must be defined and non-empty")

# How many invitations one paste may create
MAX_BULK = 200

# A dump of the whole database, at start and then every hour (0 turns it off).
# Skipped when nothing changed since the last one.
DUMP_INTERVAL = float(os.getenv("DUMP_INTERVAL_SECONDS", "3600"))
DUMP_DIR = pathlib.Path(os.getenv("DUMP_DIR") or pathlib.Path(__file__).parent / "dumps")
# Every change, as it happens (see audit.py); next to the dumps unless told otherwise
AUDIT = AuditLog(os.getenv("AUDIT_LOG") or DUMP_DIR / "audit.jsonl")


@asynccontextmanager
async def lifespan(app):
    try:
        # Every request looks an invitation up by its code: without an index,
        # each one reads the whole collection
        invites.create_index("key", unique=True)
    except PyMongoError:
        logging.getLogger("uvicorn.error").exception("Could not create the index on invites.key")
    dumper = PeriodicDumper(db, DUMP_DIR, DUMP_INTERVAL) if DUMP_INTERVAL > 0 else None
    if dumper:
        dumper.start()
    yield
    if dumper:
        dumper.stop()


# The interactive API docs describe every route to anyone: only when asked (locally)
API_DOCS = os.getenv("API_DOCS", "0") == "1"
app = FastAPI(
    title="Wedding RSVP API", lifespan=lifespan,
    docs_url="/docs" if API_DOCS else None,
    redoc_url="/redoc" if API_DOCS else None,
    openapi_url="/openapi.json" if API_DOCS else None,
)

DEFAULT_CORS_ORIGINS = "https://theodor-emma.fr,https://www.theodor-emma.fr,https://theodor-emma.github.io"

app.add_middleware(
    CORSMiddleware,
    # Only the site itself, unless the environment says otherwise ("*" locally)
    allow_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGINS).split(",") if o.strip()],
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# ── Database ──────────────────────────────────────────────────────────────────

client  = MongoClient(
    os.getenv("MONGODB_URI", "mongodb://localhost:27017"),
    serverSelectionTimeoutMS=3000,  # fail fast instead of hanging ~30s
)
db      = client[os.getenv("MONGODB_DB", "wedding")]
invites = db["invites"]


@app.exception_handler(PyMongoError)
def mongo_error_handler(request: Request, exc: PyMongoError):
    return JSONResponse(
        status_code=503,
        content={"detail": "Database unavailable"},
    )

# ── Models ────────────────────────────────────────────────────────────────────

GuestName = Annotated[str, Field(max_length=MAX_NAME_LEN)]


class InvitedGuest(BaseModel):
    name:     GuestName
    is_child: bool = False


class NewInviteRequest(BaseModel):
    guests:               List[InvitedGuest] = Field(default_factory=list, max_length=MAX_GUESTS)
    label:                str = Field("", max_length=MAX_LABEL_LEN)
    language:             str = "en"
    extra_guests_allowed: int = 0
    # "And your children": no number to give, the allowance is the maximum
    extras_are_children:  bool = False
    pizza_party_invited:  bool = False
    email:                str = Field("", max_length=MAX_EMAIL_LEN)
    responsible:          str = Field("", max_length=MAX_NAME_LEN)
    # Shorthand for one adult
    name:                 Optional[str] = Field(None, max_length=MAX_NAME_LEN)


class EditInviteRequest(BaseModel):
    guests:               Optional[List[InvitedGuest]] = Field(None, max_length=MAX_GUESTS)
    label:                Optional[str] = Field(None, max_length=MAX_LABEL_LEN)
    language:             Optional[str] = None
    extra_guests_allowed: Optional[int] = None
    extras_are_children:  Optional[bool] = None
    pizza_party_invited:  Optional[bool] = None
    email:                Optional[str] = Field(None, max_length=MAX_EMAIL_LEN)
    responsible:          Optional[str] = Field(None, max_length=MAX_NAME_LEN)


class BulkInviteRequest(BaseModel):
    invites: List[NewInviteRequest] = Field(default_factory=list, max_length=MAX_BULK)


# ── What guests send: validated strictly ──

RsvpText = Annotated[str, Field(max_length=MAX_RSVP_TEXT_LEN)]
InviteKey = Annotated[str, Path(max_length=MAX_RSVP_TEXT_LEN)]


class StrictModel(BaseModel):
    """Wrong types and unknown fields are refused, never coerced or ignored."""
    model_config = ConfigDict(strict=True, extra="forbid")


class GuestAnswer(StrictModel):
    id:        Optional[RsvpText] = None
    name:      RsvpText = ""
    # Required for people the invitees add, including their own sons and daughters,
    # who may be adults; the hosts decide it for everyone else
    is_child:  Optional[bool] = None
    attending: bool = False
    diet:      RsvpText = "none"
    allergies: RsvpText = ""
    choir:     bool = False
    brunch:    bool = False
    pizza_party: bool = False


class RSVPRequest(StrictModel):
    guests: List[GuestAnswer] = Field(default_factory=list, max_length=MAX_GUESTS)
    notes:  str = Field("", max_length=MAX_NOTES_LEN)

    @field_validator("notes")
    @classmethod
    def notes_fit_in_bytes(cls, value: str) -> str:
        # The limit above counts characters; one can take 4 bytes
        if len(value.encode("utf-8")) > MAX_NOTES_BYTES:
            raise ValueError(f"notes are longer than {MAX_NOTES_BYTES} bytes")
        return value

# ── Helpers ───────────────────────────────────────────────────────────────────

# Wrong admin keys per address: at most 10 a minute and 30 an hour. Once blocked,
# even the right key is refused until the failures age out.
admin_limiter = FailureLimiter(limits=((60, 10), (3600, 30)))


def require_admin(
    request: Request,
    admin_key: str = "",
    x_admin_key: Annotated[str, Header(alias="X-Admin-Key")] = "",
) -> None:
    """Dependency for every admin route: the secret, from an address not guessing it.

    The admin page sends the key as the X-Admin-Key header, which servers do not
    log. The `admin_key` query parameter still works for scripts, but ends up in
    access logs.
    """
    host = request.client.host if request.client else ""
    key = x_admin_key or admin_key or ""
    # Bytes, so that a non-ASCII key is simply wrong instead of a TypeError
    wrong = not secrets.compare_digest(key.encode(), ADMIN_SECRET.encode())
    if admin_limiter.attempt(host, failed=wrong):
        raise HTTPException(status_code=429, detail="Too many wrong admin keys. Try again later.")
    if wrong:
        raise HTTPException(status_code=403, detail="Forbidden")


AdminAccess = Annotated[None, Depends(require_admin)]


def load_invite(key: str, with_history: bool = True) -> dict:
    cleaned = clean_key(key)
    # The history can be the largest part of the document, and only the admin
    # routes need it: guest requests leave it in the database
    fields = {"_id": 0} if with_history else {"_id": 0, "history": 0}
    # The exact code first: older codes may contain characters the map rewrites
    doc = invites.find_one({"key": cleaned}, fields) if cleaned else None
    if not doc and cleaned:
        doc = invites.find_one({"key": canonical_key(cleaned)}, fields)
    if not doc:
        raise HTTPException(status_code=404, detail="Invite not found")
    return normalize_invite(doc)


# Unknown codes per IPv4 address or IPv6 /64 network: at most 10 a minute and 20 an hour
guess_limiter = FailureLimiter()
# Every guest request per invitation code, valid or not: at most 30 a minute, 300 an hour
code_limiter = CodeLimiter(limits=((60, 30), (3600, 300)))


def guest_invite(key: str, request: Request) -> dict:
    """`load_invite` for the guest routes, which refuse an address guessing codes."""
    host = request.client.host if request.client else ""
    if guess_limiter.blocked(host) or code_limiter.attempt(clean_key(key), failed=True):
        raise HTTPException(
            status_code=429,
            detail="Too many attempts. Please wait a few minutes and try again.",
        )
    try:
        return load_invite(key, with_history=False)
    except HTTPException as exc:
        if exc.status_code == 404:
            guess_limiter.record_failure(host)
        raise


NOTES_IN_HISTORY = 500   # characters of the guests' message kept in each history/audit entry


def shorten_notes(changes: list) -> list:
    """A long message would be copied whole into every entry: keep its start and length."""
    def short(text):
        if isinstance(text, str) and len(text) > NOTES_IN_HISTORY:
            return f"{text[:NOTES_IN_HISTORY]}… ({len(text)} characters)"
        return text
    return [
        {**c, "from": short(c["from"]), "to": short(c["to"])}
        if c.get("field") == "notes" and "guest_id" not in c else c
        for c in changes
    ]


def save_changes(invite: dict, update: dict, actor: str, unset: tuple = (),
                 inc: Optional[dict] = None, always_log: bool = False,
                 action: str = "", extra_changes: tuple = ()) -> None:
    """Write `update`, and add what it changed to the invitation's history.

    `always_log` adds an entry even when nothing changed, so that every guest
    submission shows up in the history. `action` names what happened when it was
    more than an edit (e.g. "cleared"). `extra_changes` are recorded on top of
    the tracked fields (e.g. the opening counts a reset forgets).
    """
    operations: dict = {"$set": update}
    if unset:
        operations["$unset"] = {field: "" for field in unset}
    if inc:
        operations["$inc"] = inc

    changes = shorten_notes(invite_changes(invite, {**invite, **update}) + list(extra_changes))
    logged = bool(changes or always_log)
    if logged:
        entry = {"at": datetime.now(timezone.utc), "by": actor, "changes": changes}
        if action:
            entry["action"] = action
        operations["$push"] = {"history": {"$each": [entry], "$slice": -MAX_HISTORY}}

    invites.update_one({"key": invite["key"]}, operations)
    if logged:
        kind = "clear" if action == "cleared" else ("rsvp" if actor == "guest" else "edit")
        AUDIT.record(kind, invite["key"], actor, changes=changes)


def named_guests(guests: list) -> list:
    """The (name, is_child) pairs that actually have a name."""
    return [(g.name.strip(), g.is_child) for g in guests if g.name.strip()]


def validate_shape(named_count: int, extra_allowed: int) -> None:
    if not 1 <= named_count <= MAX_NAMED_GUESTS:
        raise HTTPException(
            status_code=400,
            detail=f"An invitation needs between 1 and {MAX_NAMED_GUESTS} names (got {named_count})",
        )
    if not 0 <= extra_allowed <= MAX_EXTRA_GUESTS:
        raise HTTPException(
            status_code=400,
            detail=f"An invitation allows between 0 and {MAX_EXTRA_GUESTS} extra guests",
        )


def apply_rsvp(invite: dict, body: RSVPRequest) -> dict:
    """Merge the submitted answers into the invitation's guest list."""
    by_id = {g["id"]: g for g in invite["guests"]}
    host_order = [g for g in invite["guests"] if g["source"] == "host"]
    # The page does not send ids for people it added: recognise them by name, so
    # replying again does not look like replacing them
    known_extras = {g["name"].casefold(): g for g in invite["guests"] if g["source"] == "guest"}

    # Only invitations asked to the party can answer yes to it
    pizza_invited = invite["pizza_party_invited"]

    answered: dict = {}
    extras: list = []

    for ans in body.guests:
        diet = ans.diet if ans.diet in DIETS else "none"
        name = (ans.name or "").strip()
        allergies = (ans.allergies or "").strip()
        target = by_id.get(ans.id or "")

        if target and target["source"] == "host":
            # The name and age are the hosts' to decide: whatever is sent is ignored
            guest = dict(target)
            guest["attending"] = bool(ans.attending)
            guest["diet"] = diet
            guest["allergies"] = allergies
            guest["choir"] = bool(ans.choir) and bool(ans.attending)
            guest["brunch"] = bool(ans.brunch) and bool(ans.attending)
            guest["pizza_party"] = pizza_invited and ans.pizza_party and ans.attending
            answered[guest["id"]] = guest
        else:
            # Someone the guests added themselves; only keep those who are coming
            if not name or not ans.attending:
                continue
            if ans.is_child is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Please say whether {name} is an adult or a child",
                )
            guest = new_guest(name, source="guest", is_child=ans.is_child)
            known = known_extras.pop(name.casefold(), None)
            if known:
                guest["id"] = known["id"]
            guest["attending"] = True
            guest["diet"] = diet
            guest["allergies"] = allergies
            guest["choir"] = bool(ans.choir)
            guest["brunch"] = bool(ans.brunch)
            guest["pizza_party"] = pizza_invited and ans.pizza_party
            extras.append(guest)

    # People the invitees add only come along with someone who was invited
    if not any(g["attending"] for g in answered.values()):
        extras = []

    if len(extras) > invite["extra_guests_allowed"]:
        raise HTTPException(
            status_code=400,
            detail=f"This invitation allows at most {invite['extra_guests_allowed']} additional guest(s)",
        )

    guests = []
    for host in host_order:
        if host["id"] in answered:
            guests.append(answered[host["id"]])
        else:
            # Not submitted → treat as not attending, keep their details
            guests.append({**host, "attending": False, "choir": False,
                           "brunch": False, "pizza_party": False})
    guests.extend(extras)

    now = datetime.now(timezone.utc)
    return {
        "guests":             guests,
        "notes":              (body.notes or "").strip(),
        "first_opened_at":    invite.get("first_opened_at") or now,
        "first_submitted_at": invite.get("first_submitted_at") or now,
        "last_submitted_at":  now,
    }

# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/invite/{key}")
def get_invite(key: InviteKey, request: Request):
    invite = guest_invite(key, request)
    # Typing the code and following a link both arrive here. The filter makes
    # sure only the very first visit is recorded, even with two at once.
    invites.update_one(
        {"key": invite["key"], "first_opened_at": None},
        {"$set": {"first_opened_at": datetime.now(timezone.utc)}},
    )
    invites.update_one(
        {"key": invite["key"]},
        {"$set": {"last_opened_at": datetime.now(timezone.utc)}, "$inc": {"open_count": 1}},
    )
    AUDIT.record("open", invite["key"], "guest")
    return public_invite(invite)


DEFAULT_BANK_NAME = "Revolut Bank UAB Vilnius Sucursala Bucuresti"
DEFAULT_BANK_ADDRESS = (
    "Bulevardul Ion Mihalache Nr. 15-17, MINDSPACE VICTORIEI, TOWER CENTER INTERNATIONAL, "
    "BIROU 111, Etaj 1, Sector 1, 011171, Bucuresti, Romania"
)


@app.get("/invite/{key}/gift")
def gift_details(key: InviteKey, request: Request):
    """Bank details, only for someone holding a valid invitation code.

    The account itself lives in the server's environment, never in the public
    repository. The bank's name and address are public, so they have defaults.
    """
    guest_invite(key, request)
    return {
        "account_holder": os.getenv("GIFT_ACCOUNT_HOLDER", "Emma Chirlomez & Theodor Moroianu"),
        "iban":           os.getenv("GIFT_IBAN", "PLACEHOLDER-IBAN"),
        "bic":            os.getenv("GIFT_BIC", "PLACEHOLDER-BIC"),
        "bank_name":      os.getenv("GIFT_BANK_NAME", DEFAULT_BANK_NAME),
        "bank_address":   os.getenv("GIFT_BANK_ADDRESS", DEFAULT_BANK_ADDRESS),
    }


@app.post("/invite/{key}/rsvp")
def submit_rsvp(key: InviteKey, body: RSVPRequest, request: Request):
    invite = guest_invite(key, request)
    update = apply_rsvp(invite, body)
    save_changes(invite, update, "guest", unset=("responded_at",),
                 inc={"submission_count": 1}, always_log=True)
    return public_invite({**invite, **update})


# ── Admin ─────────────────────────────────────────────────────────────────────

@app.get("/admin/responses")
def list_responses(_: AdminAccess):
    return [admin_invite(normalize_invite(doc)) for doc in invites.find({}, {"_id": 0})]


@app.get("/admin/invites/{key}/history")
def invite_history(key: str, _: AdminAccess):
    """Every recorded submission and edit of one invitation, newest first."""
    return admin_history(load_invite(key))


def build_invite(body: NewInviteRequest) -> dict:
    """Validate one creation request and shape the document it describes."""
    people = named_guests(body.guests)
    if not people and body.name and body.name.strip():
        people = [(body.name.strip(), False)]

    extra = MAX_EXTRA_GUESTS if body.extras_are_children else body.extra_guests_allowed
    validate_shape(len(people), extra)

    return new_invite(
        guests=people,
        label=body.label,
        extra_guests_allowed=extra,
        extras_are_children=body.extras_are_children,
        pizza_party_invited=body.pizza_party_invited,
        language=body.language,
        email=body.email,
        responsible=body.responsible,
    )


@app.post("/admin/invites")
def create_invite(body: NewInviteRequest, _: AdminAccess):

    invite = build_invite(body)
    invites.insert_one(dict(invite))
    AUDIT.record("create", invite["key"], "admin", invite=invite)
    return admin_invite(invite)


@app.post("/admin/invites/bulk")
def create_invites(body: BulkInviteRequest, _: AdminAccess):
    """Create a whole pasted list at once — all of it, or none of it."""

    if not body.invites:
        raise HTTPException(status_code=400, detail="No invitations to add")

    built, problems = [], []
    for i, entry in enumerate(body.invites):
        try:
            built.append(build_invite(entry))
        except HTTPException as exc:
            problems.append(f"line {i + 1}: {exc.detail}")

    if problems:
        raise HTTPException(status_code=400, detail="; ".join(problems[:10]))

    invites.insert_many([dict(inv) for inv in built])
    for inv in built:
        AUDIT.record("create", inv["key"], "admin", invite=inv, bulk=len(built))
    return {"created": [admin_invite(inv) for inv in built]}


@app.patch("/admin/invites/{key}")
def edit_invite(key: str, body: EditInviteRequest, _: AdminAccess):
    invite = load_invite(key)

    host_guests = [g for g in invite["guests"] if g["source"] == "host"]
    extras      = [g for g in invite["guests"] if g["source"] == "guest"]

    if body.guests is not None:
        # Keep each position's answers where a person is still on the list
        rebuilt = []
        for i, (name, is_child) in enumerate(named_guests(body.guests)):
            if i < len(host_guests):
                rebuilt.append({**host_guests[i], "name": name, "is_child": is_child})
            else:
                rebuilt.append(new_guest(name, is_child=is_child))
        host_guests = rebuilt

    for_children = (
        body.extras_are_children
        if body.extras_are_children is not None
        else invite["extras_are_children"]
    )
    if for_children:
        extra = MAX_EXTRA_GUESTS
    elif body.extra_guests_allowed is not None:
        extra = body.extra_guests_allowed
    else:
        # Leaving "their children" with no number given means nobody extra
        extra = 0 if invite["extras_are_children"] else invite["extra_guests_allowed"]
    validate_shape(len(host_guests), extra)

    pizza_invited = (
        body.pizza_party_invited
        if body.pizza_party_invited is not None
        else invite["pizza_party_invited"]
    )
    guests = host_guests + extras[:extra]
    if not pizza_invited:
        guests = [{**g, "pizza_party": False} for g in guests]

    update = {
        "guests":               guests,
        "extra_guests_allowed": extra,
        "extras_are_children":  for_children,
        "pizza_party_invited":  pizza_invited,
        "label":                body.label if body.label is not None else invite["label"],
        "language":             body.language if body.language in LANGUAGES else invite["language"],
        "email":                clean_email(body.email) if body.email is not None else invite["email"],
        "responsible":          body.responsible.strip() if body.responsible is not None
                                else invite["responsible"],
    }
    # The allowance is now explicit, so an old type must no longer override it
    save_changes(invite, update, "admin", unset=("invite_type",))
    return admin_invite({**invite, **update})


@app.post("/admin/invites/{key}/clear")
def clear_answer(key: str, _: AdminAccess):
    """Forget the guests' reply, as if they had never opened the invitation.

    Every invited guest goes back to "no answer", the people the guests added
    themselves and their notes are removed, and when it was opened or submitted
    (and how often) is forgotten. The invitation, its code, who is on it and the
    history stay; the history records the reset, with the dates and counts it
    forgot.
    """
    invite = load_invite(key)
    if not responded(invite) and not invite.get("open_count") and not invite.get("first_opened_at"):
        raise HTTPException(status_code=400, detail="This invitation was never opened or answered")

    guests = [
        {**g, "attending": None, "diet": "none", "allergies": "",
         "choir": False, "brunch": False, "pizza_party": False}
        for g in invite["guests"] if g["source"] == "host"
    ]
    tracking = ("first_opened_at", "last_opened_at", "open_count",
                "first_submitted_at", "last_submitted_at", "submission_count")
    update = {
        "guests": guests,
        "notes":  "",
        **{field: (0 if field.endswith("_count") else None) for field in tracking},
    }
    forgotten = tuple(
        {"field": field, "from": invite.get(field), "to": update[field]}
        for field in tracking if invite.get(field) != update[field]
    )
    save_changes(invite, update, "admin", unset=("responded_at",),
                 always_log=True, action="cleared", extra_changes=forgotten)
    return admin_invite({**invite, **update})


@app.delete("/admin/invites/{key}")
def delete_invite(key: str, _: AdminAccess):

    # Taken out whole, so the log keeps what nothing else will
    gone = invites.find_one_and_delete({"key": clean_key(key)}, projection={"_id": 0})
    if gone is None:
        raise HTTPException(status_code=404, detail="Invite not found")
    AUDIT.record("delete", gone["key"], "admin", invite=gone)
    return {"success": True}
