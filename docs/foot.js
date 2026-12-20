// Page « Analyse map foot » : les stats lues par l'iMac arrivent chiffrées (foot.enc, branche data).
// Le mot de passe ne quitte jamais l'appareil : il sert ici, dans le navigateur, à retrouver la clé qui déchiffre le fichier.
(() => {
  const KEY_STORE = 'footKey', REFRESH_MS = 10 * 60e3, RETRY_MS = 60e3;
  const COLUMNS = [['min', 'Min'], ['s', 'Tirs'], ['sot', 'Cad.'], ['xg', 'xG'], ['g', 'But'], ['kp', 'PC'], ['xa', 'xA'], ['a', 'PD']];
  const STAT_KEYS = COLUMNS.map(([k]) => k);
  const stored = k => { try { return localStorage.getItem(k); } catch { return null; } };
  const store = (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} };
  const foot = { enc: null, data: null, key: stored(KEY_STORE), n: [5, 10].includes(Number(stored('footN'))) ? Number(stored('footN')) : 3, sort: null, side: 0, full: false,
                 busy: false, at: 0, missing: false, wrong: false, opening: false };

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const dec2 = x => (Math.round(x * 100) / 100).toFixed(2).replace('.', ',');
  const dec1 = x => (Math.round(x * 10) / 10).toFixed(1).replace('.', ',');
  const parisDay = d => new Intl.DateTimeFormat('fr-CA', { timeZone: 'Europe/Paris' }).format(d);
  const hour = new Intl.DateTimeFormat('fr-FR', { timeZone: 'Europe/Paris', hour: '2-digit', minute: '2-digit' });
  const shortDay = new Intl.DateTimeFormat('fr-FR', { timeZone: 'Europe/Paris', day: '2-digit', month: '2-digit' });
  const label = (full, short) => `<span class="ft-l">${full}</span><span class="ft-s">${short}</span>`;
  const matchId = () => (location.hash.match(/^#m=(.+)$/) || [])[1] || null;
  const ago = iso => {
    const min = Math.round((Date.now() - new Date(iso)) / 60000);
    return min < 1 ? "à l'instant" : min < 60 ? `il y a ${min} min` : `il y a ${Math.floor(min / 60)} h ${String(min % 60).padStart(2, '0')}`;
  };

  // ---------------------------------------------------------- chiffrement (AES-256-GCM, clé PBKDF2-SHA256)
  const bytes = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const base64 = b => btoa(String.fromCharCode(...b));
  async function derive(pass, enc) {
    const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(pass.normalize('NFC')), 'PBKDF2', false, ['deriveBits']);
    const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: bytes(enc.salt), iterations: enc.iter }, base, 256);
    return base64(new Uint8Array(bits));
  }
  async function decrypt(key, enc) {
    const k = await crypto.subtle.importKey('raw', bytes(key), 'AES-GCM', false, ['decrypt']);
    const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes(enc.iv) }, k, bytes(enc.data));
    return JSON.parse(new TextDecoder().decode(plain));
  }

  async function fetchEnc() {
    if (foot.busy) return;
    foot.busy = true;
    foot.at = Date.now();
    try {
      const url = lastSha ? `https://raw.githubusercontent.com/${REPO}/${lastSha}/foot.enc`
        : `https://raw.githubusercontent.com/${REPO}/data/foot.enc?t=${Date.now()}`;
      const r = await fetch(url, { cache: 'no-store' });
      foot.missing = r.status === 404;
      if (r.ok) {
        const enc = await r.json();
        const changed = enc.iv !== foot.enc?.iv;
        foot.enc = enc;
        if (foot.key && (changed || !foot.data)) {
          try { foot.data = await decrypt(foot.key, enc); }
          catch { foot.key = null; foot.data = null; store(KEY_STORE, null); }  // mot de passe changé depuis : on le redemande
        }
      }
    } catch {}
    foot.busy = false;
    render();
  }

  async function unlock(pass) {
    foot.opening = true;
    foot.wrong = false;
    render();
    try {
      const key = await derive(pass, foot.enc);
      foot.data = await decrypt(key, foot.enc);
      foot.key = key;
      store(KEY_STORE, key);
    } catch { foot.wrong = true; }
    foot.opening = false;
    render();
  }

  // ---------------------------------------------------------- données d'une équipe
  function teamData(lg, name) {
    const d = foot.data;
    const ids = (d.teams[`${lg}|${name}`] || []).slice(0, foot.n);
    const games = ids.map(id => d.matches[id]).filter(Boolean).map(m => {
      const side = m.h === name ? 0 : 1;
      return { ...m, side, opp: side ? m.h : m.a, gf: side ? m.sa : m.sh, ga: side ? m.sh : m.sa };
    });
    const players = new Map();
    for (const g of games) for (const row of g.pl) {
      const p = Object.fromEntries(d.cols.map((c, i) => [c, row[i]]));
      if (p.t !== g.side) continue;
      if (!players.has(p.id)) players.set(p.id, { id: p.id, n: p.n, p: p.p, rows: {}, ...Object.fromEntries(STAT_KEYS.map(k => [k, 0])) });
      const t = players.get(p.id);
      t.rows[g.id] = p;
      for (const k of STAT_KEYS) t[k] += p[k];
    }
    return { ids, games, players: [...players.values()] };
  }

  // ---------------------------------------------------------- liste des matchs
  function fixtureRow(f) {
    const d = foot.data, want = [f.home, f.away].flatMap(t => (d.teams[`${f.lg}|${t}`] || []).slice(0, foot.n));
    const ok = want.filter(id => d.matches[id]?.pl.length).length;
    const tag = new Date(f.start) <= Date.now() ? 'commencé' : ok < want.length ? `${ok}/${want.length} lus` : '';
    return `<a class="ft-fx" href="#m=${esc(f.id)}"><span class="ft-t">${hour.format(new Date(f.start))}</span>
      <span class="ft-teams">${esc(f.home)} – ${esc(f.away)}</span>${tag ? `<span class="ft-tag">${tag}</span>` : ''}<span class="ft-go">›</span></a>`;
  }

  function renderList() {
    const d = foot.data;
    const fx = d.fixtures.filter(f => new Date(f.start) > Date.now() - 2.5 * 3600e3);
    const block = (title, day) => {
      const rows = fx.filter(f => parisDay(new Date(f.start)) === day);
      if (!rows.length) return '';
      return `<h2 class="ft-day">${title}</h2>` + d.leagues.map(l => {
        const mine = rows.filter(f => f.lg === l.id);
        return mine.length ? `<div class="ft-lg"><div class="ft-lg-h">${esc(l.name)} <span>· ${esc(l.country)}</span></div>${mine.map(fixtureRow).join('')}</div>` : '';
      }).join('');
    };
    const html = block("Aujourd'hui", parisDay(new Date())) + block('Demain', parisDay(new Date(Date.now() + 864e5)));
    return (d.read < d.total ? `<div class="ft-note">Lecture en cours : ${d.read} matchs lus sur ${d.total}. La page se complète toute seule.</div>` : '')
      + (html || '<div class="ft-empty">Aucun match aujourd\'hui ni demain dans ces compétitions.</div>');
  }

  // ---------------------------------------------------------- détail d'un match
  const gameLabel = g => `${g.start ? shortDay.format(new Date(g.start)) : ''} <span class="ft-m">${g.side ? 'à' : 'vs'}</span> ${esc(g.opp)}`;
  // Compétition d'un match (affichée quand l'historique mélange championnat, coupes et Europe)
  const compOf = g => (g.c || foot.data.leagues.find(l => l.id === g.lg)?.name || '').replace(/ - Phase de ligue$/, '')
    .replace(/^Ligue des Nations UEFA - /, 'Ligue des nations · ').replace(/^Championnat du Monde( - Phase Finale)?$/, 'Coupe du monde')
    .replace(/^Championnat du Monde - Qualification$/, 'Qualif. Coupe du monde');

  function teamTable(t, all) {
    if (!t.games.length) return '<div class="ft-tw"><div class="ft-empty">Matchs pas encore lus.</div></div>';
    const stat = (g, k, f) => g.st[k] ? f(g.st[k][g.side]) : '–';
    const mean = (k, f) => {
      const v = t.games.filter(g => g.st[k]).map(g => g.st[k][g.side]);
      return v.length ? f(v.reduce((a, b) => a + b, 0) / v.length) : '–';
    };
    const rows = t.games.map(g => {
      const cls = g.gf > g.ga ? 'w' : g.gf < g.ga ? 'l' : 'd';
      return `<tr><td>${gameLabel(g)}${all ? `<span class="ft-pp">${esc(compOf(g))}</span>` : ''}</td>
        <td><span class="ft-res ${cls}">${g.gf}-${g.ga}</span></td><td>${stat(g, 'pos', v => `${v} %`)}</td><td>${stat(g, 'sh', v => v)}</td>
        <td>${stat(g, 'sot', v => v)}</td><td>${stat(g, 'xg', dec2)}</td></tr>`;
    }).join('');
    return `<div class="ft-tw"><table><thead><tr><th>Match</th><th>Score</th><th>${label('Possession', 'Poss.')}</th><th>Tirs</th><th>${label('Cadrés', 'Cad.')}</th><th>xG</th></tr></thead>
      <tbody>${rows}<tr class="ft-avg"><td>Moyenne</td><td></td><td>${mean('pos', v => `${Math.round(v)} %`)}</td><td>${mean('sh', dec1)}</td><td>${mean('sot', dec1)}</td><td>${mean('xg', dec2)}</td></tr></tbody></table></div>`;
  }

  // Une ligne par match pour chaque joueur, même s'il n'a pas joué
  function playerLines(t, p) {
    const cell = (r, k) => `<td class="${r[k] ? '' : 'ft-zero'}">${k === 'xg' || k === 'xa' ? dec2(r[k]) : k === 'min' ? `${r[k]}'` : r[k]}</td>`;
    return t.games.map(g => {
      const r = p.rows[g.id];
      if (!g.pl.length) return `<tr class="ft-abs"><td>${gameLabel(g)}</td><td colspan="${COLUMNS.length}">stats indisponibles</td></tr>`;
      if (!r) return `<tr class="ft-abs"><td>${gameLabel(g)}</td><td colspan="${COLUMNS.length}">n'a pas joué</td></tr>`;
      return `<tr><td>${gameLabel(g)}</td>${COLUMNS.map(([k]) => cell(r, k)).join('')}</tr>`;
    }).join('');
  }

  function playerTable(t) {
    if (!t.players.length) return '<div class="ft-tw"><div class="ft-empty">Stats joueurs pas encore lues.</div></div>';
    const by = foot.sort;
    const list = [...t.players].sort((a, b) => by ? b[by] - a[by] : (b.xg + b.xa) - (a.xg + a.xa));
    // Les titres sont répétés à chaque joueur : la liste est longue et ils sortiraient vite de l'écran
    const heads = COLUMNS.map(([k, c]) => `<td class="ft-sort ${by === k ? 'on' : ''}" data-ftsort="${k}">${c}</td>`).join('');
    const rows = list.map(p => `<tr class="ft-ph"><td><span class="ft-pn">${esc(p.n)}</span><span class="ft-pp">${esc(p.p)}</span></td>${heads}</tr>${playerLines(t, p)}`).join('');
    return `<div class="ft-tw"><table><tbody>${rows}</tbody></table></div>`;
  }

  // Lignes de classement : [rang, équipe, MJ, V, N, D, buts marqués, buts encaissés, points]
  function standingTable(rows, mark) {
    const line = ([rank, team, mj, v, n, l, gf, ga, pts], group) => `<tr class="${mark.includes(team) ? 'ft-me' : ''}"><td>${rank}. ${esc(team)}${group ? `<span class="ft-pp">${esc(group)}</span>` : ''}</td>
      <td>${mj}</td><td>${v}</td><td>${n}</td><td>${l}</td><td>${gf}</td><td>${ga}</td><td>${gf > ga ? '+' : ''}${gf - ga}</td><td><b>${pts}</b></td></tr>`;
    return `<div class="ft-tw"><table><thead><tr><th>Équipe</th><th>MJ</th><th>V</th><th>N</th><th>D</th><th>${label('Buts marqués', 'BM')}</th><th>${label('Buts encaissés', 'BE')}</th><th>Diff</th><th>Pts</th></tr></thead>
      <tbody>${rows.map(r => line(r.row, r.group)).join('')}</tbody></table></div>`;
  }

  function standing(f) {
    const groups = foot.data.tables?.[f.lg] || [], teams = [f.home, f.away];
    const mine = teams.flatMap(team => groups.flatMap(g => g.rows.filter(r => r[1] === team).map(row => ({ row, group: g.name }))));
    if (!mine.length) return '';
    const body = foot.full
      ? groups.filter(g => g.rows.some(r => teams.includes(r[1]))).map(g => `${g.name ? `<h4>${esc(g.name)}</h4>` : ''}${standingTable(g.rows.map(row => ({ row })), teams)}`).join('')
      : standingTable(mine, []);
    return `<h4>Classement</h4>${body}<button class="ft-more" data-ftfull="1">${foot.full ? 'Réduire' : 'Voir tout le classement'}</button>`;
  }

  function renderMatch(id) {
    const d = foot.data, f = d.fixtures.find(x => x.id === id);
    if (!f) return '<a class="ft-back" href="#">‹ Tous les matchs</a><div class="ft-empty">Ce match n\'est plus dans la liste.</div>';
    const league = d.leagues.find(l => l.id === f.lg), start = new Date(f.start), all = !!league?.all;
    const block = (name, i) => {
      const t = teamData(f.lg, name);
      const missing = Math.min(foot.n, (d.teams[`${f.lg}|${name}`] || []).length) - t.games.filter(g => g.pl.length).length;
      return `<section class="ft-team ${foot.side === i ? '' : 'off'}"><h3>${esc(name)}</h3>
        ${missing > 0 ? `<div class="ft-note">${missing} match(s) pas encore lu(s) pour cette équipe.</div>` : ''}
        <h4>${foot.n} derniers matchs${all ? ', toutes compétitions' : ' de championnat'}</h4>${teamTable(t, all)}
        <h4>Joueurs, match par match</h4>${playerTable(t)}</section>`;
    };
    return `<a class="ft-back" href="#">‹ Tous les matchs</a>
      <div class="ft-head"><div class="ft-ttl">${esc(f.home)} – ${esc(f.away)}</div>
        <div class="small">${esc(league?.name)} · ${parisDay(start) === parisDay(new Date()) ? "aujourd'hui" : 'demain'} à ${hour.format(start)}</div></div>
      ${standing(f)}
      <div class="ft-seg ft-pick"><button class="${foot.side === 0 ? 'on' : ''}" data-ftside="0">${esc(f.home)}</button><button class="${foot.side === 1 ? 'on' : ''}" data-ftside="1">${esc(f.away)}</button></div>
      <div class="ft-grid">${block(f.home, 0)}${block(f.away, 1)}</div>
      <p class="small">Chaque joueur a une ligne par match, du plus récent au plus ancien, sur les ${foot.n} derniers matchs ${all ? 'toutes compétitions (matchs amicaux non comptés)' : 'de championnat (coupes et Europe non comptées)'}. MJ : matchs joués, BM : buts marqués, BE : buts encaissés, Cad. : tirs cadrés, PC : passes clés, PD : passes décisives. Joueurs classés par xG + xA cumulés ; touchez un titre de colonne pour les classer sur le total de cette stat.</p>`;
  }

  function lockScreen() {
    return `<div class="ft-lock"><h2>Analyse map foot</h2><p class="small">Page privée. Entrez votre mot de passe : les données sont déchiffrées ici, sur cet appareil.</p>
      <form id="ft-form"><input id="ft-pass" type="password" autocomplete="current-password" placeholder="Mot de passe" aria-label="Mot de passe" ${foot.opening ? 'disabled' : ''}>
      <button type="submit" ${foot.opening ? 'disabled' : ''}>${foot.opening ? 'Ouverture…' : 'Ouvrir'}</button></form>
      ${foot.wrong ? '<div class="ft-wrong">Mot de passe incorrect.</div>' : ''}</div>`;
  }

  window.renderFoot = () => {
    if (!foot.busy && Date.now() - foot.at > (foot.enc ? REFRESH_MS : RETRY_MS)) setTimeout(fetchEnc);
    let body;
    if (foot.data) {
      const id = matchId();
      body = `<div class="ft-top"><h2>Analyse map foot</h2>
        <div class="ft-seg">${[3, 5, 10].map(n => `<button class="${foot.n === n ? 'on' : ''}" data-ftn="${n}">${n} matchs</button>`).join('')}</div>
        <span class="ft-at small">Données ${ago(foot.data.at)}</span><button class="ft-lockbtn" data-ftlock="1">Verrouiller</button></div>
        ${id ? renderMatch(id) : renderList()}`;
    }
    else if (foot.enc) body = lockScreen();
    else if (foot.missing) body = '<div class="ft-empty">Les données ne sont pas encore publiées. La page se remplira toute seule.</div>';
    else body = '<div class="ft-empty">Chargement…</div>';
    return `<section class="ft">${body}</section>`;
  };

  // Page « Écarts », basket européen : l'historique des joueurs voyage dans ce même fichier chiffré
  window.footVault = () => {
    if (foot.key && !foot.busy && Date.now() - foot.at > (foot.enc ? REFRESH_MS : RETRY_MS)) setTimeout(fetchEnc);
    return { locked: !foot.key, data: foot.data };
  };

  // Le site se redessine à chaque passage : on ne touche pas au champ pendant la saisie du mot de passe
  window.footTyping = () => {
    const i = document.getElementById('ft-pass');
    return !!i && (document.activeElement === i || !!i.value);
  };

  document.addEventListener('submit', e => {
    if (e.target.id !== 'ft-form') return;
    e.preventDefault();
    const i = document.getElementById('ft-pass'), pass = i.value;
    i.value = '';
    i.blur();
    if (pass) unlock(pass);
  });
  document.addEventListener('click', e => {
    const t = e.target.closest('[data-ftn], [data-ftside], [data-ftsort], [data-ftfull], [data-ftlock]');
    if (!t) return;
    if (t.dataset.ftn) { foot.n = Number(t.dataset.ftn); store('footN', foot.n); }
    else if (t.dataset.ftside) foot.side = Number(t.dataset.ftside);
    else if (t.dataset.ftsort) foot.sort = foot.sort === t.dataset.ftsort ? null : t.dataset.ftsort;
    else if (t.dataset.ftfull) foot.full = !foot.full;
    else { foot.key = null; foot.data = null; store(KEY_STORE, null); }
    render();
  });
  window.addEventListener('hashchange', () => {
    if (state.page !== 'foot') return;
    foot.side = 0;
    foot.full = false;
    render();
    window.scrollTo(0, 0);
  });
})();
