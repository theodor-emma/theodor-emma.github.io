// ── Config ───────────────────────────────────────────────────────────────────
const API_BASE = (window.RSVP_CONFIG && window.RSVP_CONFIG.apiBase) || 'http://localhost:8000';

// The page's language: index.html is English; fr.html and ro.html load it
// with <html lang="fr"> / "ro". Text written in index.html is switched by
// ../lang.css; text this script writes picks its language with tr().
const LANG = document.documentElement.lang;

/** The text in the page's language. */
function tr(en, fr, ro) {
  return { en, fr, ro }[LANG] ?? en;
}

const MAX_TEXT = 99;   // the RSVP API refuses longer names and allergies
const DIETS = ['none', 'vegetarian', 'vegan'];
const DIET_LABELS = {
  none:       tr('No restrictions', 'Aucune restriction', 'Fără restricții'),
  vegetarian: tr('Vegetarian', 'Végétarien', 'Vegetarian'),
  vegan:      tr('Vegan', 'Végétalien', 'Vegan'),
};

// answers mirror the guest list while the form is being filled in
// `failed` is what the error screen's "Try again" repeats: 'load' (of `loadingKey`) or 'submit'
const state = { key: null, invite: null, answers: [], failed: null, loadingKey: null };

// Codes are printed in uppercase; forgive spaces, dashes and lower case
function cleanKey(raw) {
  return (raw || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
}

// ── Screen management ────────────────────────────────────────────────────────

function showScreen(id, errorMsg) {
  document.querySelectorAll('.screen').forEach(s => { s.hidden = true; });
  const el = document.getElementById(id);
  if (el) {
    el.hidden = false;
    const canGoBack = !!previousScreen(id);
    el.querySelectorAll('.btn-back').forEach(b => { b.hidden = !canGoBack; });
  }
  if (id === 'screen-key') {
    const errEl = document.getElementById('key-error');
    if (errEl) errEl.textContent = errorMsg || '';
  }
}

/**
 * The step before `id` in the form, worked out from the current answers
 * rather than a history stack, so it always matches the path forward.
 * The first step leads back to the stored response when updating one.
 */
function previousScreen(id) {
  if (!state.invite) return null;
  const first = isSimpleInvite() ? 'screen-question' : 'screen-attendance';
  switch (id) {
    case 'screen-question':
    case 'screen-attendance':
      return state.invite.responded ? 'screen-already' : null;
    case 'screen-details':
      return first;
    case 'screen-notes':
      return attendingAnswers().length ? 'screen-details' : first;
    default:
      return null;
  }
}

function goBack() {
  const current = document.querySelector('.screen:not([hidden])');
  const prev = current && previousScreen(current.id);
  if (!prev) return;
  // Answers live in `state`, so re-rendering keeps what was typed
  if (prev === 'screen-attendance') renderAttendance();
  if (prev === 'screen-details')    renderDetails();
  showScreen(prev);
}

function showError(msg) {
  showScreen('screen-error');
  document.getElementById('error-text').textContent = msg;
}

// ── API ───────────────────────────────────────────────────────────────────────

/** `typed`: the guest just entered the code, so a wrong one is reported under the input. */
async function fetchInvite(key, typed = false) {
  state.loadingKey = key;
  showScreen('screen-loading');
  try {
    const res = await fetch(API_BASE + '/invite/' + encodeURIComponent(key));
    if (res.status === 404 || res.status === 429) {
      const msg = res.status === 429
        ? tr('Too many attempts. Please wait a few minutes and try again.',
             'Trop de tentatives. Veuillez patienter quelques minutes et réessayer.',
             'Prea multe încercări. Vă rugăm să așteptați câteva minute și să încercați din nou.')
        : tr('Invite code not found. Please check and try again.',
             "Code d'invitation introuvable. Veuillez vérifier et réessayer.",
             'Cod de invitație negăsit. Vă rugăm să verificați și să încercați din nou.');
      state.failed = null;      // a wrong code is not worth retrying as is
      if (typed) showScreen('screen-key', msg);
      else       showError(msg);
      return;
    }
    if (!res.ok) throw new Error('server');

    state.key = key;
    state.failed = null;
    rememberCode(key);
    adoptInvite(await res.json());

    if (state.invite.responded) {
      renderSummary();
      showScreen('screen-already');
    } else {
      startForm();
    }
  } catch (e) {
    state.failed = 'load';
    showError(tr('Unable to connect. Please try again later.',
                 'Impossible de se connecter. Veuillez réessayer plus tard.',
                 'Nu se poate conecta. Vă rugăm să încercați mai târziu.'));
  }
}

async function submitRSVP() {
  showScreen('screen-loading');
  try {
    const res = await fetch(
      API_BASE + '/invite/' + encodeURIComponent(state.key) + '/rsvp',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          notes: (document.getElementById('notes') || {}).value || '',
          guests: state.answers
            .filter(a => !a.isExtra || (hostIsComing() && a.name.trim()))
            .map(a => ({
              id:        a.isExtra ? null : a.id,
              name:      a.name.trim(),
              is_child:  a.isExtra ? a.isChild : undefined,
              attending: !!a.attending,
              diet:      a.attending ? a.diet : 'none',
              allergies: a.attending ? a.allergies.trim() : '',
              choir:     a.attending ? !!a.choir : false,
              brunch:    a.attending ? !!a.brunch : false,
              pizza_party: a.attending ? !!a.pizzaParty : false,
            })),
        }),
      }
    );
    if (!res.ok) throw new Error('server');

    state.failed = null;
    adoptInvite(await res.json());
    renderSummary();
    showScreen('screen-already');
  } catch (e) {
    // Keep the answers: "Try again" goes back to the last step, still filled in
    state.failed = 'submit';
    showError(tr('Failed to submit your response. Please try again.',
                 "Échec de l'envoi. Veuillez réessayer.",
                 'Trimiterea a eșuat. Vă rugăm să încercați din nou.'));
  }
}

// ── Invite → answers ─────────────────────────────────────────────────────────

function adoptInvite(data) {
  state.invite = data;

  const fresh = !data.responded;
  state.answers = data.guests.map(g => ({
    id:        g.id,
    name:      g.name || '',
    isExtra:   g.source === 'guest',
    isChild:   g.is_child === true,
    attending: g.source === 'guest' || (g.attending === null ? fresh : !!g.attending),
    diet:      DIETS.includes(g.diet) ? g.diet : 'none',
    allergies: (g.allergies || '').slice(0, MAX_TEXT),   // older replies may be longer
    choir:     g.choir === true,
    brunch:    g.brunch === true,
    pizzaParty: g.pizza_party === true,
  }));

  // One person who may bring one more: offer the companion's row up front
  if (isPlusOne() && !state.answers.some(a => a.isExtra)) {
    state.answers.push(blankExtra());
  }

  document.querySelectorAll('.guest-name').forEach(el => {
    el.textContent = (state.answers[0] && state.answers[0].name) || data.label;
  });
  document.querySelectorAll('.invite-label').forEach(el => { el.textContent = data.label; });

  const notes = document.getElementById('notes');
  if (notes) notes.value = data.notes || '';
}

function blankExtra() {
  // isChild stays null until they choose: nothing is assumed
  return { id: null, name: '', isExtra: true, isChild: null, attending: true, diet: 'none', allergies: '', choir: false, brunch: false, pizzaParty: false };
}

function isPlusOne() {
  return state.invite.extra_guests_allowed === 1
    && state.answers.filter(a => !a.isExtra).length === 1;
}

function extraCount() {
  return state.answers.filter(a => a.isExtra).length;
}

/** A lone invitee with nobody to add gets the plain accept / decline screen. */
function isSimpleInvite() {
  return state.answers.length === 1 && !state.invite.extra_guests_allowed;
}

function startForm() {
  if (isSimpleInvite()) {
    showScreen('screen-question');
  } else {
    renderAttendance();
    showScreen('screen-attendance');
  }
}

// ── Attendance screen ─────────────────────────────────────────────────────────

function renderAttendance() {
  const host = document.getElementById('guest-attendance');
  if (!host) return;
  host.innerHTML = '';

  state.answers.forEach((answer, idx) => {
    const row = document.createElement('div');
    row.className = 'guest-row' + (answer.isExtra ? ' is-added' : '');

    if (answer.isExtra) {
      const input = document.createElement('input');
      input.type        = 'text';
      input.className   = 'guest-row-input';
      input.maxLength   = MAX_TEXT;
      const nameLabel = state.invite.extras_are_children
        ? tr("Child's name", "Nom de l'enfant", 'Numele copilului')
        : tr("Guest's name", 'Nom de la personne', 'Numele persoanei');
      input.placeholder = nameLabel;
      input.value       = answer.name;
      input.setAttribute('aria-label', nameLabel);
      input.addEventListener('input', () => { answer.name = input.value; });
      row.appendChild(input);
    } else {
      const name = document.createElement('p');
      name.className   = 'guest-row-name';
      name.textContent = answer.name;
      keepAsTyped(name);
      row.appendChild(name);
    }

    // Someone they add is coming, by definition: only the invitees are asked
    if (!answer.isExtra) row.appendChild(buildToggle(answer, idx));

    // Asked for sons and daughters too: they may well be grown up
    if (answer.isExtra) row.appendChild(buildAgeChoice(answer));

    if (answer.isExtra && !isPlusOne()) {
      const remove = document.createElement('button');
      remove.type      = 'button';
      remove.className = 'guest-row-remove';
      remove.title     = tr('Remove', 'Retirer', 'Ștergeți');
      remove.setAttribute('aria-label', tr('Remove', 'Retirer', 'Ștergeți'));
      remove.textContent = '×';
      remove.addEventListener('click', () => {
        state.answers.splice(idx, 1);
        renderAttendance();
      });
      row.appendChild(remove);
    }

    host.appendChild(row);
  });

  const addBtn = document.getElementById('btn-add-guest');
  if (addBtn) {
    const canAdd = !isPlusOne()
      && extraCount() < (state.invite.extra_guests_allowed || 0);
    addBtn.hidden = !canAdd;
    addBtn.textContent = state.invite.extras_are_children
      ? tr('+ Add a child', '+ Ajouter un enfant', '+ Adăugați un copil')
      : tr('+ Add someone', '+ Ajouter une personne', '+ Adăugați o persoană');
  }

  const err = document.getElementById('attendance-error');
  if (err) err.textContent = '';

  updateNextLabel();
}

function buildToggle(answer, idx) {
  const wrap = document.createElement('div');
  wrap.className = 'toggle';

  [['yes', tr('Coming',
              'Présent(e)',
              'Prezent(ă)')], ['no', tr("Can't come", 'Absent(e)', 'Absent(ă)')]].forEach(([val, text]) => {
    const btn = document.createElement('button');
    btn.type      = 'button';
    btn.className = 'toggle-btn' + ((val === 'yes') === !!answer.attending ? ' is-on' : '');
    btn.textContent = text;
    btn.addEventListener('click', () => {
      answer.attending = val === 'yes';
      wrap.querySelectorAll('.toggle-btn').forEach(b => {
        b.classList.toggle('is-on', b === btn);
      });
      updateNextLabel();
    });
    wrap.appendChild(btn);
  });

  wrap.dataset.idx = String(idx);
  return wrap;
}

/** Adult or child, for someone the invitees add. Neither is selected at first. */
function buildAgeChoice(answer) {
  const wrap = document.createElement('div');
  wrap.className = 'toggle age-choice';
  wrap.setAttribute('role', 'group');
  wrap.setAttribute('aria-label', tr('Adult or child', 'Adulte ou enfant', 'Adult sau copil'));

  [[false, tr('Adult (13+)', 'Adulte (13+)', 'Adult (13+)')],
   [true,  tr('Child', 'Enfant', 'Copil')]]
    .forEach(([isChild, text]) => {
      const btn = document.createElement('button');
      btn.type      = 'button';
      btn.className = 'toggle-btn' + (answer.isChild === isChild ? ' is-on' : '');
      btn.textContent = text;
      btn.setAttribute('aria-pressed', String(answer.isChild === isChild));
      btn.addEventListener('click', () => {
        // Tapping the chosen one again undoes the choice: a row nobody fills
        // in (a plus-one's cannot be removed) must be able to go back to empty
        answer.isChild = answer.isChild === isChild ? null : isChild;
        wrap.querySelectorAll('.toggle-btn').forEach(b => {
          const on = b === btn && answer.isChild !== null;
          b.classList.toggle('is-on', on);
          b.setAttribute('aria-pressed', String(on));
        });
      });
      wrap.appendChild(btn);
    });

  return wrap;
}

/** Names compared the way the server matches people (Python's casefold): case and spacing aside. */
function nameKey(name) {
  return name.trim().replace(/\s+/g, ' ').toLowerCase().replace(/ß/g, 'ss');
}

/**
 * Whether someone added has the same name as another person on the invitation.
 * The server recognises the people a guest added by name, so two alike would
 * be mixed up the next time the answers are changed.
 */
function hasDuplicateName(added) {
  const seen = new Set(state.answers.filter(a => !a.isExtra).map(a => nameKey(a.name)));
  for (const a of added) {
    const key = nameKey(a.name);
    if (!key) continue;
    if (seen.has(key)) return true;
    seen.add(key);
  }
  return false;
}

/** People the invitees add only come along with someone who was invited. */
function hostIsComing() {
  return state.answers.some(a => !a.isExtra && a.attending);
}

function attendingAnswers() {
  return state.answers.filter(a => a.isExtra
    ? hostIsComing() && a.name.trim()
    : a.attending);
}

function updateNextLabel() {
  const btn = document.getElementById('btn-attendance-next');
  if (btn) btn.textContent = tr('Continue', 'Continuer', 'Continuați');
}

// ── Details (diet + allergies) screen ─────────────────────────────────────────

function renderDetails() {
  const host = document.getElementById('guest-details');
  if (!host) return;
  host.innerHTML = '';

  attendingAnswers().forEach((answer, i) => {
    const block = document.createElement('div');
    block.className = 'guest-detail';

    if (!isSimpleInvite()) {
      const name = document.createElement('p');
      name.className   = 'guest-detail-name';
      name.textContent = answer.name.trim() || tr('Your guest',
                                                  'Votre accompagnant',
                                                  'Însoțitorul dumneavoastră');
      if (answer.name.trim()) keepAsTyped(name);
      block.appendChild(name);
    }

    const radios = document.createElement('div');
    radios.className = 'radio-row';
    DIETS.forEach(diet => {
      const label = document.createElement('label');
      label.className = 'radio-item';

      const input = document.createElement('input');
      input.type    = 'radio';
      input.name    = 'diet-' + i;
      input.value   = diet;
      input.checked = answer.diet === diet;
      input.addEventListener('change', () => { answer.diet = diet; });

      const span = document.createElement('span');
      span.textContent = DIET_LABELS[diet];

      label.append(input, span);
      radios.appendChild(label);
    });
    block.appendChild(radios);

    const allergies = document.createElement('input');
    allergies.type        = 'text';
    allergies.className   = 'dietary-other';
    allergies.maxLength   = MAX_TEXT;
    allergies.placeholder = tr('Allergies (nuts, shellfish…)',
                               'Allergies (fruits à coque, fruits de mer…)',
                               'Alergii (nuci, fructe de mare…)');
    allergies.value       = answer.allergies;
    allergies.setAttribute('aria-label', tr('Allergies', 'Allergies', 'Alergii'));
    allergies.addEventListener('input', () => { answer.allergies = allergies.value; });
    block.appendChild(allergies);

    host.appendChild(block);
  });
}

// ── Response summary ─────────────────────────────────────────────────────────

function renderSummary() {
  const host = document.getElementById('summary');
  if (!host) return;
  host.innerHTML = '';

  const guests = state.invite.guests;
  const anyAttending = guests.some(g => g.attending);

  if (!anyAttending) {
    host.appendChild(summaryRow(
      tr('Attendance', 'Présence', 'Prezență'),
      tr('Not attending', 'Absent(e)', 'Absent(ă)'),
    ));
  } else {
    guests.forEach(g => {
      const bits = [g.attending ? tr('Coming',
                                     'Présent(e)',
                                     'Prezent(ă)') : tr("Can't come", 'Absent(e)', 'Absent(ă)')];
      if (g.attending) {
        if (g.is_child) bits.push(tr('Child', 'Enfant', 'Copil'));
        if (g.diet && g.diet !== 'none') bits.push(DIET_LABELS[g.diet]);
        if (g.allergies) bits.push(tr('Allergies', 'Allergies', 'Alergii') + ': ' + g.allergies);
        if (g.choir) bits.push(tr('Would like to sing in the choir',
                                  'Souhaite chanter dans la chorale',
                                  'Dorește să cânte în cor'));
        if (g.pizza_party) bits.push(tr('Coming to the Friday pizza party',
                                        'Sera à la soirée pizza du vendredi',
                                        'Vine la petrecerea cu pizza de vineri'));
        if (g.brunch) bits.push(tr('Coming to the Sunday brunch',
                                   'Sera au brunch du dimanche',
                                   'Vine la brunch-ul de duminică'));
      }
      host.appendChild(summaryRow(g.name || tr('Your guest',
                                               'Votre accompagnant',
                                               'Însoțitorul dumneavoastră'), bits.join(' · '),
                                  { labelAsTyped: !!g.name }));
    });
  }

  if (state.invite.notes) {
    host.appendChild(summaryRow(tr('Comments', 'Commentaires', 'Comentarii'), state.invite.notes,
                                { valueAsTyped: true }));
  }
}

/**
 * People's names and the guests' own words must reach the screen as typed. A
 * browser translating the page would otherwise turn "Gene" into "Embarrassed"
 * (French "gêné"), or a guest's comment into something they never wrote.
 */
function keepAsTyped(el) {
  el.translate = false;
  el.classList.add('notranslate');      // what Google Translate looks for
  return el;
}

function summaryRow(label, value, { labelAsTyped = false, valueAsTyped = false } = {}) {
  const row = document.createElement('div');
  row.className = 'summary-row';
  const l = document.createElement('p');
  l.className = 'summary-label';
  l.textContent = label;
  if (labelAsTyped) keepAsTyped(l);
  const v = document.createElement('p');
  v.className = 'summary-value';
  v.textContent = value;
  if (valueAsTyped) keepAsTyped(v);
  row.append(l, v);
  return row;
}

// ── Helpers ───────────────────────────────────────────────────────────────────

/**
 * The information page shows the bank details to anyone with a valid code:
 * hand it over, so guests coming from here don't have to type it again.
 */
function rememberCode(key) {
  try { localStorage.setItem('wedding_invite_code', key); } catch (_) {}
  document.querySelectorAll('a[href*="info/"]').forEach(a => {
    try {
      const url = new URL(a.href);
      url.searchParams.set('invite', key);
      a.href = url.toString();
    } catch (_) {}
  });
}

function updateLangLinks(key) {
  document.querySelectorAll('.lang-switcher a').forEach(a => {
    try {
      const url = new URL(a.href);
      if (key) url.searchParams.set('invite', key);
      else     url.searchParams.delete('invite');
      a.href = url.toString();
    } catch (_) {}
  });
}

function goToDetails() {
  renderDetails();
  showScreen('screen-details');
}

/**
 * One yes/no question for everyone coming: a single checkbox when only one
 * person is coming, otherwise one per name.
 */
function renderChecklist(blockId, listId, field, attendees, soloLabel) {
  const block = document.getElementById(blockId);
  const list  = document.getElementById(listId);
  if (!block || !list) return;

  block.hidden = attendees.length === 0;
  list.innerHTML = '';
  attendees.forEach(answer => {
    const label = document.createElement('label');
    label.className = 'choir-item';

    const box = document.createElement('input');
    box.type    = 'checkbox';
    box.checked = !!answer[field];
    box.addEventListener('change', () => { answer[field] = box.checked; });

    const text = document.createElement('span');
    // One invitee needs no name — just the question
    text.textContent = attendees.length === 1
      ? soloLabel
      : (answer.name.trim() || tr('Your guest',
                                  'Votre accompagnant',
                                  'Însoțitorul dumneavoastră'));
    if (attendees.length !== 1 && answer.name.trim()) keepAsTyped(text);

    label.append(box, text);
    list.appendChild(label);
  });
}

/** Last step: the optional events (when anyone is coming) and a free-text note. */
function goToNotes() {
  const attendees = attendingAnswers();
  renderChecklist('pizza-block', 'pizza-list', 'pizzaParty',
                  state.invite.pizza_party_invited ? attendees : [],
                  tr('Yes, I will come to the pizza party',
                     'Oui, je viendrai à la soirée pizza',
                     'Da, voi veni la petrecerea cu pizza'));
  renderChecklist('brunch-block', 'brunch-list', 'brunch', attendees,
                  tr('Yes, I will come to the brunch',
                     'Oui, je viendrai au brunch',
                     'Da, voi veni la brunch'));
  renderChecklist('choir-block', 'choir-list', 'choir', attendees,
                  tr('Yes, I would like to sing in the choir',
                     'Oui, je souhaite chanter dans la chorale',
                     'Da, aș dori să cânt în cor'));

  const submit = document.getElementById('btn-submit');
  if (submit) {
    submit.textContent = attendees.length
      ? tr('Confirm attendance', 'Confirmer ma présence', 'Confirmați prezența')
      : tr('Send response', 'Envoyer ma réponse', 'Trimiteți răspunsul');
  }

  showScreen('screen-notes');
}

// ── Boot ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  // Attributes can't be switched by lang.css, so they are set here
  const keyInput0 = document.getElementById('key-input');
  if (keyInput0) keyInput0.placeholder = tr('Your invite code',
                                            "Votre code d'invitation",
                                            'Codul invitației');
  const notes0 = document.getElementById('notes');
  if (notes0) notes0.placeholder = tr('Comments or notes for us…',
                                      'Commentaires ou remarques pour nous…',
                                      'Comentarii sau mențiuni pentru noi…');
  updateNextLabel();

  const urlKey = cleanKey(new URLSearchParams(window.location.search).get('invite'));

  if (urlKey) {
    updateLangLinks(urlKey);
    fetchInvite(urlKey);
  } else {
    showScreen('screen-key');
  }

  // ── Key screen ──
  const keyInput = document.getElementById('key-input');
  keyInput.addEventListener('input', () => {
    const cleaned = cleanKey(keyInput.value);
    if (cleaned !== keyInput.value) keyInput.value = cleaned;
  });
  document.getElementById('key-submit').addEventListener('click', () => {
    const val = cleanKey(keyInput.value);
    if (!val) return;
    // Keep the code in the address (for reloads and the language links) without reloading
    const url = new URL(window.location.href);
    url.searchParams.set('invite', val);
    history.replaceState(null, '', url.toString());
    updateLangLinks(val);
    fetchInvite(val, true);
  });
  keyInput.addEventListener('keydown', e => {
    if (e.key === 'Enter') document.getElementById('key-submit').click();
  });

  // ── Single invitee: accept / decline ──
  document.getElementById('btn-yes').addEventListener('click', () => {
    state.answers[0].attending = true;
    goToDetails();
  });
  document.getElementById('btn-no').addEventListener('click', () => {
    state.answers[0].attending = false;
    goToNotes();
  });

  // ── Group invitation: who is coming ──
  document.getElementById('btn-add-guest').addEventListener('click', () => {
    if (extraCount() >= (state.invite.extra_guests_allowed || 0)) return;
    state.answers.push(blankExtra());
    renderAttendance();
  });

  document.getElementById('btn-attendance-next').addEventListener('click', () => {
    const err = document.getElementById('attendance-error');
    // A row left empty simply means nobody was added
    const added = hostIsComing() ? state.answers.filter(a => a.isExtra) : [];
    const missingName = added.some(a => !a.name.trim() && a.isChild !== null);
    if (missingName) {
      if (err) err.textContent = tr('Please enter a name for each additional guest, or tap Adult / Child again to leave the row empty.',
                                    'Merci d’indiquer le nom de chaque personne supplémentaire, ou de toucher à nouveau Adulte / Enfant pour laisser la ligne vide.',
                                    'Vă rugăm să completați numele fiecărei persoane adăugate sau să apăsați din nou pe Adult / Copil pentru a lăsa rândul gol.');
      return;
    }
    if (hasDuplicateName(added)) {
      if (err) err.textContent = tr('Two people have the same name. Please tell them apart, for example with a surname.',
                                    'Deux personnes ont le même nom. Merci de les distinguer, par exemple avec le nom de famille.',
                                    'Două persoane au același nume. Vă rugăm să le diferențiați, de exemplu adăugând numele de familie.');
      return;
    }
    const missingAge = added.some(a => a.name.trim() && a.isChild === null);
    if (missingAge) {
      if (err) err.textContent = tr('Please say whether each additional guest is an adult or a child.',
                                    'Merci d’indiquer si chaque personne supplémentaire est un adulte ou un enfant.',
                                    'Vă rugăm să precizați dacă fiecare persoană adăugată este adult sau copil.');
      return;
    }
    if (err) err.textContent = '';

    if (attendingAnswers().length) goToDetails();
    else                           goToNotes();
  });

  // ── Meals → choir and comments ──
  document.getElementById('btn-details-next').addEventListener('click', goToNotes);

  // ── Back, on every form step ──
  document.querySelectorAll('.btn-back').forEach(el => el.addEventListener('click', goBack));

  // ── Last screen: submit ──
  document.getElementById('btn-submit').addEventListener('click', submitRSVP);

  // ── Update an existing response ──
  document.querySelectorAll('.btn-update').forEach(el => {
    el.addEventListener('click', () => {
      adoptInvite(state.invite);          // reload the stored answers into the form
      startForm();
    });
  });

  // ── Error: retry ──
  document.getElementById('btn-retry').addEventListener('click', () => {
    if (state.failed === 'submit' && state.invite)  showScreen('screen-notes');
    else if (state.failed === 'load' && state.loadingKey) fetchInvite(state.loadingKey);
    else                                            showScreen('screen-key');
  });
});
