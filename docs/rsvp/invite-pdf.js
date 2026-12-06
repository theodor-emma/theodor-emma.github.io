// Invitation → PDF, for the admin dashboard.
//
// Each invitation becomes one A5 page that mirrors the RSVP page: the castle
// drawing as a border around the cream card, plus a QR code and the short link
// to the RSVP page in the invitees' language.
//
// Needs (loaded by admin.html): jsPDF, html2canvas, qrcode.

window.InvitePDF = (function () {
  const LANGUAGES = ['en', 'fr', 'ro'];

  const CHURCH_URL  = 'https://www.allier-auvergne-tourisme.com/xixe-sia-cle/dompierre-sur-besbre/eglise-saint-joseph/4685050';
  const CHATEAU_URL = 'https://www.beauvoir-bourbonnais.fr/';

  const STRINGS = {
    en: {
      eyebrow:      'Wedding Invitation',
      addressed:    'We joyfully invite',
      date:         'Saturday, 7 August 2027',
      ceremony:     { label: 'Ceremony', place: 'Église Saint-Joseph, Dompierre-sur-Besbre, France', url: CHURCH_URL },
      reception:    { label: 'Reception', place: 'Château de Beauvoir, Bourbonnais, France', url: CHATEAU_URL },
      rsvpTitle:    'Please reply',
      replyBy:      'Please reply by 1 March 2027',
      rsvpHint:     'Scan the code, or visit',
      codeLabel:    'Invitation code',
      plusOne:      'and the guest of your choice',
      children:     'and your children',
      extras:       n => 'and up to ' + NUMBERS.en[n] + ' ' + (n === 1 ? 'guest' : 'guests') + ' of your choice',
    },
    fr: {
      eyebrow:      'Invitation au mariage',
      addressed:    'Nous avons la joie d’inviter',
      date:         'Le samedi 7 août 2027',
      ceremony:     { label: 'Cérémonie', place: 'Église Saint-Joseph, Dompierre-sur-Besbre, France', url: CHURCH_URL },
      reception:    { label: 'Réception', place: 'Château de Beauvoir, Bourbonnais, France', url: CHATEAU_URL },
      rsvpTitle:    'Réponse souhaitée',
      replyBy:      'Merci de répondre avant le 1er mars 2027',
      rsvpHint:     'Scannez le code, ou rendez-vous sur',
      codeLabel:    'Code d’invitation',
      plusOne:      'et la personne de votre choix',
      children:     'et vos enfants',
      extras:       n => 'et jusqu’à ' + NUMBERS.fr[n] + ' personne' + (n === 1 ? '' : 's') + ' de votre choix',
    },
    ro: {
      eyebrow:      'Invitație de Nuntă',
      addressed:    'Avem plăcerea de-a vă invita',
      date:         'Sâmbătă, 7 august 2027',
      ceremony:     { label: 'Ceremonia', place: 'Église Saint-Joseph, Dompierre-sur-Besbre, France', url: CHURCH_URL },
      reception:    { label: 'Recepția', place: 'Château de Beauvoir, Bourbonnais, Franța', url: CHATEAU_URL },
      rsvpTitle:    'Vă rugăm să confirmați',
      replyBy:      'Până la 1 martie 2027',
      rsvpHint:     'Scanați codul sau accesați',
      codeLabel:    'Codul invitației',
      plusOne:      'și persoana pe care o doriți',
      children:     'și copiii dumneavoastră',
      extras:       n => 'și încă ' + NUMBERS.ro[n] + ' ' + (n === 1 ? 'persoană' : 'persoane') + ' la alegerea dumneavoastră',
    },
  };

  // Spelled out — "and up to 3 guests" reads like a quota on an invitation
  const NUMBERS = {
    en: [ '', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight' ],
    fr: [ '', 'une', 'deux', 'trois', 'quatre', 'cinq', 'six', 'sept', 'huit' ],
    ro: [ '', 'o', 'două', 'trei', 'patru', 'cinci', 'șase', 'șapte', 'opt' ],
  };

  // ── Links ──────────────────────────────────────────────────────────────────

  function normalizeBase(baseUrl) {
    const base = (baseUrl || 'https://theodor-emma.fr/rsvp/').trim();
    return base.endsWith('/') ? base : base + '/';
  }

  function rsvpUrl(key, lang, baseUrl) {
    const page = lang === 'fr' ? 'fr.html' : lang === 'ro' ? 'ro.html' : '';
    return normalizeBase(baseUrl) + page + '?invite=' + encodeURIComponent(key);
  }

  function prettyUrl(key, lang, baseUrl) {
    return rsvpUrl(key, lang, baseUrl).replace(/^https?:\/\//, '');
  }

  /** Short address to print — guests type this and then enter their code. */
  function prettyBase(baseUrl) {
    return normalizeBase(baseUrl).replace(/^https?:\/\//, '').replace(/\/$/, '');
  }

  // ── Card ───────────────────────────────────────────────────────────────────

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function langOf(invite, override) {
    if (LANGUAGES.includes(override)) return override;
    return LANGUAGES.includes(invite.language) ? invite.language : 'en';
  }

  function hostGuestNames(invite) {
    return (invite.guests || [])
      .filter(g => g.source !== 'guest' && g.name)
      .map(g => g.name);
  }

  function addressee(invite) {
    if (invite.label) return invite.label;
    if (invite.display_label) return invite.display_label;
    const names = hostGuestNames(invite);
    if (!names.length) return '—';
    if (names.length === 1) return names[0];
    return names.slice(0, -1).join(', ') + ' & ' + names[names.length - 1];
  }

  function extraNote(invite, s) {
    if (invite.extras_are_children) return s.children;
    const allowed = invite.extra_guests_allowed || 0;
    if (!allowed) return '';
    if (allowed === 1 && hostGuestNames(invite).length === 1) return s.plusOne;
    return s.extras(allowed);
  }

  let dividerImage = null;

  /**
   * The rule with its star, drawn once on a canvas: laid out from separate
   * elements, html2canvas rounds each one differently and they drift apart.
   */
  function drawDivider() {
    const canvas = document.createElement('canvas');
    canvas.width  = 1040;     // 260 × 16 px, at four times the size for print
    canvas.height = 64;
    const ctx = canvas.getContext('2d');

    ctx.fillStyle = '#d4b37a';
    ctx.fillRect(0, 30, 456, 4);
    ctx.fillRect(584, 30, 456, 4);

    // The star from the RSVP page, centred on the line
    ctx.fillStyle = '#b8975a';
    ctx.translate(488, 0);
    ctx.scale(64 / 24, 64 / 24);
    ctx.fill(new Path2D('M12 0Q13.8 10.2 24 12Q13.8 13.8 12 24Q10.2 13.8 0 12Q10.2 10.2 12 0Z'));
    return canvas.toDataURL('image/png');
  }

  function divider() {
    dividerImage = dividerImage || drawDivider();
    const line = document.createElement('img');
    line.className = 'ic-divider';
    line.src = dividerImage;
    line.alt = '';
    return line;
  }

  /** Easier to read aloud and to copy; the RSVP page ignores the space. */
  function printedCode(key) {
    return String(key).replace(/^(.{4})(.{4})$/, '$1 $2');
  }

  /**
   * Build the invitation card element.
   * `qrDataUrl` and `backdrop` may be null (nothing is drawn for them).
   */
  function buildCard(invite, opts) {
    const o    = opts || {};
    const lang = langOf(invite, o.lang);
    const s    = STRINGS[lang];

    const card = el('div', 'invite-card');
    card.setAttribute('lang', lang);
    if (o.backdrop) {
      const img = document.createElement('img');
      img.className = 'ic-backdrop';
      img.src = o.backdrop;
      img.alt = '';
      card.appendChild(img);
    }

    const panel = el('div', 'ic-panel');
    panel.appendChild(el('div', 'ic-frame'));
    ['tl', 'tr', 'bl', 'br'].forEach(c => panel.appendChild(el('span', 'ic-corner ' + c)));

    panel.appendChild(el('p', 'ic-eyebrow', s.eyebrow));
    const names = el('p', 'ic-names');
    names.appendChild(document.createTextNode('Emma Chirlomez'));
    names.appendChild(el('span', 'ic-amp', '&'));
    names.appendChild(document.createTextNode('Theodor Moroianu'));
    panel.appendChild(names);
    panel.appendChild(el('p', 'ic-date', s.date));

    [s.ceremony, s.reception].forEach(venue => {
      const line = el('p', 'ic-venue');
      line.appendChild(el('span', 'ic-venue-label', venue.label));
      const place = el('span', 'ic-venue-place', venue.place);
      // Picked up after rasterising and turned into a PDF link annotation
      place.dataset.pdfLink = venue.url;
      line.appendChild(place);
      panel.appendChild(line);
    });

    // Equal free space on both sides of each divider puts it midway
    panel.appendChild(el('div', 'ic-spacer'));
    panel.appendChild(divider());
    panel.appendChild(el('div', 'ic-spacer'));

    panel.appendChild(el('p', 'ic-label', s.addressed));
    panel.appendChild(el('p', 'ic-addressed', addressee(invite)));

    const listed = hostGuestNames(invite);
    if (invite.label && listed.length) {
      const list = el('div', 'ic-guest-list');
      listed.forEach(name => list.appendChild(el('p', 'ic-guest-name', name)));
      panel.appendChild(list);
    }
    const note = extraNote(invite, s);
    if (note) panel.appendChild(el('p', 'ic-extra-note', note));

    panel.appendChild(el('div', 'ic-spacer'));
    panel.appendChild(divider());
    panel.appendChild(el('div', 'ic-spacer'));

    const rsvp = el('div', 'ic-rsvp');
    rsvp.dataset.pdfLink = rsvpUrl(invite.key, lang, o.baseUrl);
    if (o.qrDataUrl) {
      const img = document.createElement('img');
      img.className = 'ic-qr';
      img.src = o.qrDataUrl;
      img.alt = '';
      rsvp.appendChild(img);
    }
    const text = el('div', 'ic-rsvp-text');
    text.appendChild(el('p', 'ic-rsvp-title', s.rsvpTitle));
    text.appendChild(el('p', 'ic-rsvp-hint ic-rsvp-deadline', s.replyBy));
    text.appendChild(el('p', 'ic-rsvp-hint', s.rsvpHint));
    text.appendChild(el('p', 'ic-rsvp-url', prettyBase(o.baseUrl)));
    text.appendChild(el('p', 'ic-label', s.codeLabel));
    text.appendChild(el('p', 'ic-code', printedCode(invite.key)));
    rsvp.appendChild(text);
    panel.appendChild(rsvp);

    card.appendChild(panel);
    return card;
  }

  // ── Rendering ──────────────────────────────────────────────────────────────

  function requireLibs() {
    const missing = [];
    if (!window.jspdf || !window.jspdf.jsPDF) missing.push('jsPDF');
    if (!window.html2canvas)                  missing.push('html2canvas');
    if (!window.QRCode)                       missing.push('qrcode');
    if (missing.length) throw new Error('Missing libraries: ' + missing.join(', '));
  }

  function qrFor(url) {
    return window.QRCode.toDataURL(url, {
      margin: 1,
      width: 480,
      errorCorrectionLevel: 'M',
      color: { dark: '#2c2416ff', light: '#faf6efff' },
    });
  }

  function loadImage(src) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error('Could not load ' + src));
      img.src = src;
    });
  }

  /**
   * The castle drawing cropped to the page and faded onto the cream, as behind
   * the RSVP card. Prepared once: the full image is far too big to redraw per page.
   */
  async function makeBackdrop() {
    const photo  = await loadImage(new URL('../chateau.jpeg', document.baseURI).href);
    const canvas = document.createElement('canvas');
    canvas.width  = 1440;
    canvas.height = 2042;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#faf6ef';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    // Full height, centred on the château, which sits right of the middle
    const cropW = photo.naturalHeight * canvas.width / canvas.height;
    const left  = Math.min(photo.naturalWidth - cropW,
                           Math.max(0, photo.naturalWidth * 0.68 - cropW / 2));
    ctx.globalAlpha = 0.5;
    ctx.drawImage(photo, left, 0, cropW, photo.naturalHeight, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.85);
  }

  function stage() {
    let host = document.getElementById('invite-pdf-stage');
    if (!host) {
      host = document.createElement('div');
      host.id = 'invite-pdf-stage';
      host.setAttribute('aria-hidden', 'true');
      // Off-screen but laid out — html2canvas needs real geometry
      host.style.cssText = 'position:fixed;left:-20000px;top:0;width:720px;z-index:-1;';
      document.body.appendChild(host);
    }
    host.innerHTML = '';
    return host;
  }

  function slug(text) {
    return (text || '')
      .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
      .replace(/[^a-zA-Z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .toLowerCase()
      .slice(0, 40) || 'invitation';
  }

  function fileNameFor(invite) {
    return `invitation-${slug(addressee(invite))}-${invite.key}.pdf`;
  }

  /** Room left between the last block and the panel's bottom padding, in px. */
  function contentSlack(card) {
    const panel = card.querySelector('.ic-panel');
    const box   = panel.getBoundingClientRect();
    const last  = panel.querySelector('.ic-rsvp').getBoundingClientRect();
    return box.bottom - parseFloat(getComputedStyle(panel).paddingBottom) - last.bottom;
  }

  /** A household of twelve would run off the page — tighten it up until it fits. */
  function fitCard(card) {
    const list = card.querySelector('.ic-guest-list');
    if (list) {
      for (let size = 17; size >= 11 && contentSlack(card) < 0; size--) {
        list.style.fontSize = size + 'px';
        if (size <= 14) list.style.gap = '0';
      }
    }
    const addressed = card.querySelector('.ic-addressed');
    for (let size = 27; size >= 19 && contentSlack(card) < 0; size--) {
      addressed.style.fontSize = size + 'px';
    }
    const names = card.querySelector('.ic-names');
    for (let size = 40; size >= 30 && contentSlack(card) < 0; size -= 2) {
      names.style.fontSize = size + 'px';
    }
  }

  /** Turn every [data-pdf-link] element into a clickable area on the current page. */
  function addLinks(doc, card, pageW, pageH) {
    const box = card.getBoundingClientRect();
    const toMmX = px => (px / box.width) * pageW;
    const toMmY = px => (px / box.height) * pageH;

    card.querySelectorAll('[data-pdf-link]').forEach(node => {
      const r = node.getBoundingClientRect();
      doc.link(
        toMmX(r.left - box.left),
        toMmY(r.top - box.top),
        toMmX(r.width),
        toMmY(r.height),
        { url: node.dataset.pdfLink }
      );
    });
  }

  /**
   * Render invitations into a single PDF (one A5 page each).
   * opts: { lang, baseUrl, scale, onProgress(done, total) }
   */
  async function renderPdf(invites, opts) {
    requireLibs();
    const o     = opts || {};
    const scale = o.scale || 2;
    const host  = stage();

    if (document.fonts && document.fonts.ready) {
      try { await document.fonts.ready; } catch (_) {}
    }

    const doc = new window.jspdf.jsPDF({ unit: 'mm', format: 'a5', orientation: 'portrait' });
    const pageW = doc.internal.pageSize.getWidth();
    const pageH = doc.internal.pageSize.getHeight();
    const backdrop = await makeBackdrop();

    try {
      for (let i = 0; i < invites.length; i++) {
        const invite = invites[i];
        const lang   = langOf(invite, o.lang);
        const url    = rsvpUrl(invite.key, lang, o.baseUrl);
        const qr     = await qrFor(url);

        const card = buildCard(invite, { lang, baseUrl: o.baseUrl, qrDataUrl: qr, backdrop });
        host.innerHTML = '';
        host.appendChild(card);
        fitCard(card);              // needs layout, so only once it is on the page

        const canvas = await window.html2canvas(card, {
          scale: scale,
          backgroundColor: '#faf6ef',
          logging: false,
          width: card.offsetWidth,
          height: card.offsetHeight,
        });

        if (i > 0) doc.addPage();
        doc.addImage(canvas.toDataURL('image/jpeg', 0.9), 'JPEG', 0, 0, pageW, pageH);
        addLinks(doc, card, pageW, pageH);

        if (o.onProgress) o.onProgress(i + 1, invites.length);
      }
    } finally {
      host.innerHTML = '';
    }

    return doc;
  }

  /** Render and save. One invitation → named file; several → a single booklet. */
  async function download(invites, opts) {
    const list = Array.isArray(invites) ? invites : [invites];
    if (!list.length) return;
    const doc = await renderPdf(list, opts);
    doc.save(list.length === 1 ? fileNameFor(list[0]) : 'invitations.pdf');
  }

  return {
    LANGUAGES, STRINGS, buildCard, fitCard, renderPdf, download, fileNameFor,
    rsvpUrl, prettyUrl, prettyBase, addressee,
  };
})();
