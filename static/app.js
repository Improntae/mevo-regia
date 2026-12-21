'use strict';
/* Mevo Regia - interfaccia.
 *
 * Lo stato della regia (show) vive nel MOTORE (il server sul Mac). Due modi:
 *  - MOTORE  (?engine): il Mac, con Chrome invisibile. Riceve le camere (WHEP),
 *    compone il programma su canvas, mixa l'audio e lo manda al server (WHIP).
 *    E' l'unico che produce il programma. Esegue lo stato show, non lo decide.
 *  - TELECOMANDO (predefinito): qualsiasi dispositivo. Guarda il programma prodotto
 *    dal Mac (WHEP video), mostra l'anteprima in locale, e manda COMANDI al server.
 */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const MODO = new URLSearchParams(location.search).has('engine') ? 'engine' : 'controllo';
const ENGINE = MODO === 'engine';
document.body.classList.add(ENGINE ? 'modo-engine' : 'modo-controllo');

async function api(percorso, corpo) {
  const opz = corpo === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(corpo) };
  const r = await fetch(percorso, opz);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.messaggio || j.errore || (j.errori || []).join('; ') || r.statusText);
  return j;
}

function durata(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0');
}

// ------------------------------------------------------------------ preferenze locali (per dispositivo)

const PREF_KEY = 'mevo-regia-v2';
const pref = Object.assign({ preset: {}, durata: 500, ascolta: false, nomeDispositivo: '', modoTrans: 'taglio' },
  JSON.parse(localStorage.getItem(PREF_KEY) || '{}'));
const salvaPref = () => localStorage.setItem(PREF_KEY, JSON.stringify(pref));

const MIO_ID = (() => {
  let id = sessionStorage.getItem('mevo-id');
  if (!id) { id = Math.random().toString(36).slice(2, 10); sessionStorage.setItem('mevo-id', id); }
  return id;
})();
function nomeDispositivo() {
  if (ENGINE) return 'Mac (motore)';
  if (pref.nomeDispositivo) return pref.nomeDispositivo;
  const p = navigator.platform || '', ua = navigator.userAgent;
  if (/iPhone/i.test(p)) return 'iPhone';
  if (/iPad/i.test(p) || (/Mac/i.test(p) && navigator.maxTouchPoints > 1)) return 'iPad';
  if (/Android/i.test(ua)) return 'Android';
  if (/Mac/i.test(p)) return 'Mac';
  if (/Win/i.test(p)) return 'Windows';
  if (/Linux/i.test(p)) return 'Linux';
  return 'Dispositivo';
}

// ------------------------------------------------------------------ stato

const SHOW0 = { seq: -1, camere: [], preview: null, program: null, trans: null, durata: 500, crop: {}, audio: { segue: true, master: 1, canali: {} } };

const S = {
  config: null,
  stato: null,
  show: SHOW0,
  avviata: false,
  cam: new Map(),
  uscita: null,
  uscitaStato: 'ferma',
  progVideo: null,   // RTCPeerConnection del programma (telecomando)
  progInFlight: false, // un tentativo di connessione al programma e' in corso
  avvioServer: null, // token di avvio del server: se cambia, il motore e' ripartito
  prendiControllo: false,
};

const porta = () => (S.stato && S.stato.porte && S.stato.porte.webrtc) || 8889;
const baseWebRTC = () => `${location.protocol}//${location.hostname}:${porta()}`;
const inOnda = () => (S.show.trans ? S.show.trans.to : S.show.program);

// ------------------------------------------------------------------ avvisi

const avvisiFissi = new Map();
function avviso(chiave, testo, tipo = '') {
  if (!testo) avvisiFissi.delete(chiave); else avvisiFissi.set(chiave, { testo, tipo });
  const box = $('#avvisi');
  if (box) box.innerHTML = [...avvisiFissi.values()].map((a) => `<div class="avviso ${a.tipo}">${a.testo}</div>`).join('');
}
function avvisoTemporaneo(testo, tipo = 'errore') {
  const k = 'tmp' + Math.random();
  avviso(k, esc(testo), tipo);
  setTimeout(() => avviso(k, ''), 6000);
}

// ------------------------------------------------------------------ WebRTC

function iceCompleto(pc, ms = 2000) {
  if (pc.iceGatheringState === 'complete') return Promise.resolve();
  return new Promise((ok) => {
    const t = setTimeout(ok, ms);
    pc.addEventListener('icegatheringstatechange', () => {
      if (pc.iceGatheringState === 'complete') { clearTimeout(t); ok(); }
    });
  });
}

// fetch con timeout: durante un riavvio del motore una richiesta puo' restare appesa
// (porta aperta ma nessuna risposta); senza timeout bloccherebbe la riconnessione.
function fetchTimeout(url, opz, ms = 6000) {
  const ac = new AbortController();
  const t = setTimeout(() => ac.abort(), ms);
  return fetch(url, Object.assign({ signal: ac.signal }, opz)).finally(() => clearTimeout(t));
}

async function whep(path, suTraccia) {
  const pc = new RTCPeerConnection();
  try {
    pc.addTransceiver('video', { direction: 'recvonly' });
    pc.addTransceiver('audio', { direction: 'recvonly' });
    pc.ontrack = (e) => suTraccia(e.track);
    await pc.setLocalDescription(await pc.createOffer());
    await iceCompleto(pc);
    const r = await fetchTimeout(`${baseWebRTC()}/${path}/whep`, {
      method: 'POST', headers: { 'Content-Type': 'application/sdp' }, body: pc.localDescription.sdp,
    }, 6000);
    if (r.status !== 201 && r.status !== 200) throw new Error('WHEP ' + r.status);
    await pc.setRemoteDescription({ type: 'answer', sdp: await r.text() });
    return pc;
  } catch (e) {
    pc.close();
    throw e;
  }
}

function parametriFmtp(sdp, codec, extra) {
  const pts = [...sdp.matchAll(new RegExp(`a=rtpmap:(\\d+) ${codec}`, 'gi'))].map((m) => m[1]);
  for (const pt of pts) {
    const re = new RegExp(`a=fmtp:${pt} ([^\\r\\n]*)`);
    if (re.test(sdp)) {
      sdp = sdp.replace(re, (_, par) => {
        const mappa = new Map(par.split(';').filter(Boolean).map((kv) => { const [k, ...v] = kv.split('='); return [k.trim(), v.join('=')]; }));
        for (const [k, v] of Object.entries(extra)) mappa.set(k, String(v));
        return `a=fmtp:${pt} ` + [...mappa].map(([k, v]) => (v === '' ? k : `${k}=${v}`)).join(';');
      });
    } else {
      const linea = Object.entries(extra).map(([k, v]) => `${k}=${v}`).join(';');
      sdp = sdp.replace(new RegExp(`(a=rtpmap:${pt} [^\\r\\n]*\\r\\n)`), `$1a=fmtp:${pt} ${linea}\r\n`);
    }
  }
  return sdp;
}
function sdpQualita(sdp, kbps) {
  sdp = parametriFmtp(sdp, 'opus/48000', { stereo: 1, 'sprop-stereo': 1, maxaveragebitrate: 128000, useinbandfec: 1 });
  sdp = parametriFmtp(sdp, 'H264/90000', { 'x-google-start-bitrate': Math.round(kbps * 0.8), 'x-google-min-bitrate': Math.round(kbps * 0.5), 'x-google-max-bitrate': kbps });
  return sdp;
}

// ------------------------------------------------------------------ camere (multiview + sorgenti)

function creaCamera(cfg, indice) {
  const el = document.createElement('div');
  el.className = 'tile';
  el.dataset.id = cfg.id;
  el.innerHTML = `
    <div class="tile-video">
      <video muted playsinline autoplay></video>
      <div class="ritaglio"></div>
      <div class="attesa">In attesa del segnale…</div>
    </div>
    <div class="tile-info"><span class="num">${indice + 1}</span><span class="nome"></span><span class="kbps"></span></div>
    <div class="vu"><i></i></div>`;
  const c = {
    id: cfg.id, cfg, indice, el,
    video: $('video', el),
    stream: new MediaStream(),
    pc: null, path: null, connessione: false, ultimoTentativo: 0, prontaDa: null,
    audio: null,
    inqOra: Object.assign({ zoom: 1, x: 0.5, y: 0.5 }, cropDi(cfg.id)),
  };
  $('.nome', el).textContent = cfg.nome;
  el.addEventListener('click', () => vaInOnda(c.id));
  c.video.addEventListener('loadeddata', () => el.classList.add('ricevuta'));
  return c;
}

function ricostruisciCamere() {
  const vecchie = S.cam;
  S.cam = new Map();
  const mv = $('#multiview');
  mv.innerHTML = '';
  S.config.camere.forEach((cfg, i) => {
    let c = vecchie.get(cfg.id);
    if (c) {
      c.cfg = cfg; c.indice = i;
      $('.nome', c.el).textContent = cfg.nome;
      $('.num', c.el).textContent = i + 1;
      vecchie.delete(cfg.id);
    } else {
      c = creaCamera(cfg, i);
    }
    S.cam.set(cfg.id, c);
    mv.appendChild(c.el);
  });
  for (const c of vecchie.values()) chiudiCamera(c);
  aggiornaSelezione();
  costruisciMixer();
}

function chiudiCamera(c) {
  if (c.pc) c.pc.close();
  c.pc = null;
  if (c.audio) { try { c.audio.src.disconnect(); c.audio.gain && c.audio.gain.disconnect(); } catch (_) { /* gia' scollegato */ } }
  c.audio = null;
}

async function connettiCamera(c, path) {
  c.connessione = true;
  c.ultimoTentativo = Date.now();
  chiudiCamera(c);
  c.stream = new MediaStream();
  c.el.classList.remove('ricevuta');
  try {
    const pc = await whep(path, (traccia) => {
      c.stream.addTrack(traccia);
      c.video.srcObject = c.stream;
      c.video.play().catch(() => {});
      if (traccia.kind === 'audio' && ENGINE) collegaAudio(c);
    });
    c.pc = pc;
    c.path = path;
    pc.addEventListener('connectionstatechange', () => {
      if (['failed', 'closed', 'disconnected'].includes(pc.connectionState) && c.pc === pc) {
        c.pc = null; c.path = null; c.el.classList.remove('ricevuta');
      }
    });
  } catch (e) {
    c.path = null;
  } finally {
    c.connessione = false;
  }
}

function pathDesiderato(c) {
  const st = (S.stato?.camere || []).find((x) => x.id === c.id);
  if (!st) return null;
  if (st.web_pronta) return 'web/' + c.id;
  if (st.pronta) {
    if (S.stato.ffmpeg && S.config.audio_per_browser && Date.now() - (c.prontaDa || Date.now()) < 6000) return null;
    return 'live/' + c.id;
  }
  return null;
}

function gestisciConnessioni() {
  for (const c of S.cam.values()) {
    const st = (S.stato?.camere || []).find((x) => x.id === c.id);
    if (st?.pronta && !c.prontaDa) c.prontaDa = Date.now();
    if (!st?.pronta) c.prontaDa = null;
    const voluto = pathDesiderato(c);
    if (c.connessione) continue;
    if (!voluto) {
      if (c.pc && !st?.pronta) { chiudiCamera(c); c.path = null; c.el.classList.remove('ricevuta'); }
      continue;
    }
    if (c.path !== voluto || !c.pc) {
      if (Date.now() - c.ultimoTentativo > 2500) connettiCamera(c, voluto);
    }
  }
}

// ------------------------------------------------------------------ programma via WHEP (telecomando)

async function connettiProgramma() {
  if (ENGINE || S.progVideo || S.progInFlight) return;
  S.progInFlight = true;
  const v = $('#video-programma');
  try {
    const stream = new MediaStream();
    const pc = await whep('program', (t) => { stream.addTrack(t); v.srcObject = stream; v.play().catch(() => {}); });
    S.progVideo = pc;
    pc.addEventListener('connectionstatechange', () => {
      if (['failed', 'closed', 'disconnected'].includes(pc.connectionState) && S.progVideo === pc) {
        S.progVideo = null;
      }
    });
  } catch (e) { /* riprovo al prossimo giro */ } finally { S.progInFlight = false; }
}

// Se il server e' ripartito (token "avvio" cambiato), le vecchie connessioni WebRTC sono morte:
// le buttiamo giu' subito cosi' il ciclo normale (gestisciConnessioni / connettiProgramma /
// avviaUscita) le rifa' da solo, senza che l'utente ricarichi la pagina.
function controllaRiavvio(avvio) {
  if (!avvio) return;
  if (S.avvioServer && S.avvioServer !== avvio) {
    for (const c of S.cam.values()) {
      chiudiCamera(c);
      c.path = null; c.connessione = false; c.prontaDa = null; c.ultimoTentativo = 0;
      c.el.classList.remove('ricevuta');
    }
    if (S.progVideo) { try { S.progVideo.close(); } catch (_) { /* gia' chiuso */ } S.progVideo = null; }
    S.progInFlight = false;
    if (ENGINE && S.uscita) { try { S.uscita.close(); } catch (_) { /* gia' chiuso */ } S.uscita = null; S.uscitaStato = 'ferma'; avviaUscita(); }
  }
  S.avvioServer = avvio;
}

// ------------------------------------------------------------------ comandi (verso il server)

function cropDi(id) {
  return S.show.crop[id] || { zoom: 1, x: 0.5, y: 0.5 };
}

function applicaShow(st) {
  if (!st || typeof st.seq !== 'number') return;
  S.show = st;
  $('#durata').value = String(st.durata);
  aggiornaSelezione();
  aggiornaPannelloInq();
  sincronizzaMixer();
  sincronizzaExtra();
}

// Comando ottimistico: applico subito in locale (reattivita') e invio al server.
let invioInFlight = false;
let invioInCoda = null;
async function comando(op, params = {}) {
  // Applica subito la parte visibile.
  if (op === 'preview' && params.cam) S.show.preview = params.cam;
  else if (op === 'crop' && params.cam) Object.assign(S.show.crop[params.cam] || (S.show.crop[params.cam] = { zoom: 1, x: 0.5, y: 0.5 }), params);
  else if (op === 'durata') { S.show.durata = params.durata; pref.durata = params.durata; salvaPref(); }
  aggiornaSelezione(); aggiornaPannelloInq();
  const payload = Object.assign({ op }, params);
  if (invioInFlight) { invioInCoda = payload; return; }
  invioInFlight = true;
  try {
    const st = await api('/api/show', payload);
    applicaShow(st);
  } catch (e) { /* il prossimo poll riallinea */ }
  finally {
    invioInFlight = false;
    if (invioInCoda) { const p = invioInCoda; invioInCoda = null; comando(p.op, p); }
  }
}

// Manda una camera in onda: taglio o dissolvenza secondo il modo scelto.
function vaInOnda(id) {
  if (!id) return;
  if (modoTrans() === 'dissolvenza' && id !== S.show.program) {
    comando('preview', { cam: id });
    comando('auto', { durata: Number($('#durata').value) || 500 });
  } else {
    comando('take', { cam: id });
  }
}
function modoTrans() {
  return pref.modoTrans === 'dissolvenza' ? 'dissolvenza' : 'taglio';
}

function aggiornaSelezione() {
  const prog = inOnda();
  for (const c of S.cam.values()) {
    c.el.classList.toggle('in-programma', c.id === S.show.program || c.id === prog);
  }
  $('#nome-programma').textContent = S.cam.get(prog)?.cfg.nome || '-';
}

// ------------------------------------------------------------------ disegno

const canvasProg = $('#canvas-programma');
const ctxProg = canvasProg.getContext('2d', { alpha: false });

function rettangoloSorgente(c, W, H) {
  const v = c.video;
  const vw = v.videoWidth, vh = v.videoHeight;
  if (!vw || !vh) return null;
  const bw = Math.min(vw, vh * W / H);
  const bh = bw * H / W;
  const z = c.inqOra.zoom;
  const sw = bw / z, sh = bh / z;
  const sx = clamp(c.inqOra.x * vw - sw / 2, 0, vw - sw);
  const sy = clamp(c.inqOra.y * vh - sh / 2, 0, vh - sh);
  return { sx, sy, sw, sh, vw, vh };
}

function disegnaCamera(ctx, id, W, H, alfa = 1) {
  const c = S.cam.get(id);
  if (!c || c.video.readyState < 2) return false;
  const r = rettangoloSorgente(c, W, H);
  if (!r) return false;
  ctx.globalAlpha = alfa;
  ctx.drawImage(c.video, r.sx, r.sy, r.sw, r.sh, 0, 0, W, H);
  ctx.globalAlpha = 1;
  return true;
}

function schermoVuoto(ctx, W, H, testo) {
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, W, H);
  if (testo) {
    ctx.fillStyle = '#5a6170';
    ctx.font = `${Math.round(H / 22)}px -apple-system, Segoe UI, sans-serif`;
    ctx.textAlign = 'center';
    ctx.fillText(testo, W / 2, H / 2);
  }
}

function fattoreTrans() {
  const t = S.show.trans;
  if (!t) return 1;
  return clamp((Date.now() - t.t0 * 1000) / t.durata, 0, 1);
}

function animaInquadrature() {
  for (const c of S.cam.values()) {
    const obi = cropDi(c.id);
    const k = 0.18;
    for (const asse of ['zoom', 'x', 'y']) {
      const d = obi[asse] - c.inqOra[asse];
      c.inqOra[asse] = Math.abs(d) < 0.0006 ? obi[asse] : c.inqOra[asse] + d * k;
    }
    const r = rettangoloSorgente(c, 16, 9);
    const rit = $('.ritaglio', c.el);
    const ritagliata = r && c.inqOra.zoom > 1.001;
    c.el.classList.toggle('con-ritaglio', !!ritagliata);
    if (ritagliata) {
      rit.style.left = (100 * r.sx / r.vw) + '%';
      rit.style.top = (100 * r.sy / r.vh) + '%';
      rit.style.width = (100 * r.sw / r.vw) + '%';
      rit.style.height = (100 * r.sh / r.vh) + '%';
    }
  }
}

function fotogramma() {
  animaInquadrature();
  // Programma: solo il MOTORE lo compone. Il telecomando lo guarda come video.
  if (ENGINE) {
    const W = canvasProg.width, H = canvasProg.height;
    ctxProg.fillStyle = '#000';
    ctxProg.fillRect(0, 0, W, H);
    const t = S.show.trans;
    let f = 1;
    if (t) {
      f = fattoreTrans();
      disegnaCamera(ctxProg, S.show.program, W, H, 1);
      disegnaCamera(ctxProg, t.to, W, H, f);
      $('#barra-trans').style.width = (f * 100) + '%';
    } else {
      if (!disegnaCamera(ctxProg, S.show.program, W, H)) {
        schermoVuoto(ctxProg, W, H, S.show.program ? 'Nessun segnale' : 'Nessuna camera');
      }
      $('#barra-trans').style.width = '0';
    }
    disegnaGrafiche(ctxProg, W, H);
    aggiornaAudio(t ? f : 1);
    autoDirettore();  // guidato dal ciclo di disegno: immune al rallentamento dei timer in background
  } else {
    // Telecomando: il programma e' il video WHEP; qui aggiorna solo i ritagli delle tile.
    const t = S.show.trans;
    $('#barra-trans').style.width = t ? (fattoreTrans() * 100) + '%' : '0';
  }
}

// ---- grafiche sovrimpresse sul programma (disegnate dal motore) ----
function _rettArr(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}
function _testoCentrato(ctx, testo, cx, cy, dim, colore) {
  ctx.fillStyle = colore; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.font = '700 ' + dim + 'px -apple-system, "Segoe UI", Roboto, sans-serif';
  for (const [i, riga] of String(testo).split('\n').entries()) ctx.fillText(riga, cx, cy + i * dim * 1.2);
}
function disegnaGrafiche(ctx, W, H) {
  const g = S.show.grafica || {};
  ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
  if (g.cartello && g.cartello.visibile) {
    ctx.fillStyle = '#0a0c10'; ctx.fillRect(0, 0, W, H);
    _testoCentrato(ctx, g.cartello.testo || '', W / 2, H / 2, Math.round(H / 14), '#fff');
  }
  if (g.countdown && g.countdown.visibile) {
    const resto = Math.max(0, (g.countdown.fine || 0) - Date.now() / 1000);
    const txt = String(Math.floor(resto / 60)).padStart(2, '0') + ':' + String(Math.floor(resto % 60)).padStart(2, '0');
    const w = W * 0.3, h = H * 0.2, x = (W - w) / 2, y = (H - h) / 2;
    ctx.fillStyle = 'rgba(0,0,0,.55)'; _rettArr(ctx, x, y, w, h, 18); ctx.fill();
    _testoCentrato(ctx, txt, W / 2, H / 2, Math.round(H / 7), '#fff');
    ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
  }
  if (g.lower && g.lower.visibile && (g.lower.riga1 || g.lower.riga2)) {
    const bx = Math.round(W * 0.05), bh = Math.round(H * (g.lower.riga2 ? 0.16 : 0.1));
    const by = H - bh - Math.round(H * 0.07), bw = Math.round(W * 0.62);
    ctx.fillStyle = 'rgba(12,14,16,.82)'; _rettArr(ctx, bx, by, bw, bh, 10); ctx.fill();
    ctx.fillStyle = '#FFDA00'; ctx.fillRect(bx, by, Math.round(W * 0.008), bh);
    const px = bx + Math.round(W * 0.025);
    ctx.fillStyle = '#fff'; ctx.textBaseline = 'alphabetic'; ctx.textAlign = 'left';
    ctx.font = '700 ' + Math.round(bh * 0.4) + 'px -apple-system, "Segoe UI", sans-serif';
    ctx.fillText(g.lower.riga1 || '', px, by + bh * (g.lower.riga2 ? 0.44 : 0.64));
    if (g.lower.riga2) {
      ctx.fillStyle = '#c7cdd8'; ctx.font = '400 ' + Math.round(bh * 0.28) + 'px -apple-system, "Segoe UI", sans-serif';
      ctx.fillText(g.lower.riga2, px, by + bh * 0.82);
    }
  }
  if (g.logo && g.logo.visibile && g.logo.testo) {
    ctx.font = '700 ' + Math.round(H * 0.035) + 'px -apple-system, "Segoe UI", sans-serif';
    ctx.textAlign = 'right'; ctx.textBaseline = 'top';
    const tw = ctx.measureText(g.logo.testo).width, pad = Math.round(H * 0.018);
    const x = W - Math.round(W * 0.03), y = Math.round(H * 0.04);
    ctx.fillStyle = 'rgba(0,0,0,.5)'; _rettArr(ctx, x - tw - pad * 2, y - pad, tw + pad * 2, Math.round(H * 0.035) + pad * 2, 8); ctx.fill();
    ctx.fillStyle = '#fff'; ctx.fillText(g.logo.testo, x - pad, y);
    ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
  }
}

// ---- regista automatico (solo motore): stacchi intelligenti + note a tempo (grafiche) ----
const _auto = { ultimo: 0, prossimo: 0, cueFatti: new Set(), inizioVisto: 0 };

// Analizza lo "spazio note": righe "mm:ss tipo: contenuto" → segnali a tempo.
function parseNote(testo) {
  const cue = [];
  for (const riga of String(testo || '').split('\n')) {
    const m = riga.match(/^\s*(\d+):(\d{1,2})\s+([a-zA-Z]+)\s*:?\s*(.*)$/);
    if (!m) continue;
    const t = Number(m[1]) * 60 + Number(m[2]);
    const tipo = m[3].toLowerCase();
    let arg = (m[4] || '').trim();
    const off = /^off\b/i.test(arg);
    if (off) arg = arg.replace(/^off\b/i, '').trim();
    cue.push({ t, tipo, off, arg });
  }
  return cue.sort((a, b) => a.t - b.t);
}

function applicaCue(cue) {
  const sez = { lower: 'lower', titolo: 'lower', logo: 'logo', bug: 'logo', cartello: 'cartello', countdown: 'countdown' }[cue.tipo];
  if (!sez) return;
  if (cue.off) { comando('grafica', { sezione: sez, visibile: false }); return; }
  if (sez === 'lower') {
    const [r1, r2] = cue.arg.split('|').map((s) => s.trim());
    comando('grafica', { sezione: 'lower', riga1: r1 || '', riga2: r2 || '', visibile: true });
  } else if (sez === 'logo') {
    comando('grafica', { sezione: 'logo', testo: cue.arg, visibile: true });
  } else if (sez === 'cartello') {
    comando('grafica', { sezione: 'cartello', testo: cue.arg, visibile: true });
  } else if (sez === 'countdown') {
    comando('grafica', { sezione: 'countdown', fine: Math.round(Date.now() / 1000) + (Number(cue.arg) || 0) * 60, visibile: true });
  }
}

function autoDirettore() {
  if (!ENGINE) return;
  const a = S.show.auto;
  if (!a || !a.attivo) { _auto.inizioVisto = 0; return; }
  // (ri)partenza puntata: azzera i segnali gia' mandati
  if (a.inizio && a.inizio !== _auto.inizioVisto) {
    _auto.inizioVisto = a.inizio; _auto.cueFatti = new Set(); _auto.ultimo = 0; _auto.prossimo = 0;
  }
  // Segnali a tempo dalle note (grafiche/overlay al minuto indicato)
  if (a.inizio && a.note) {
    const trascorso = Date.now() / 1000 - a.inizio;
    const cue = parseNote(a.note);
    for (let i = 0; i < cue.length; i++) {
      if (!_auto.cueFatti.has(i) && trascorso >= cue[i].t) { _auto.cueFatti.add(i); applicaCue(cue[i]); }
    }
  }
  // Stacchi intelligenti
  const pronte = [...S.cam.values()].filter((c) => c.video && c.video.readyState >= 2 && c.video.videoWidth > 0);
  if (pronte.length < 2 || S.show.trans) return;
  const ora = Date.now() / 1000;
  if (a.modo === 'audio') {
    if (ora - _auto.ultimo < 2.5) return;  // isteresi: non rimbalzare
    let best = null, bestLv = -1;
    for (const c of pronte) { const lv = c.audio ? livello(c.audio.analyser, c.audio.buf) : 0; if (lv > bestLv) { bestLv = lv; best = c; } }
    if (best && best.id !== S.show.program && bestLv > 0.12) { comando('take', { cam: best.id, auto: true }); _auto.ultimo = ora; }
  } else {
    // "A ritmo": durata dello stacco variabile (0,7-1,3× la cadenza) e camera non prevedibile, come un vero regista.
    if (!_auto.prossimo) _auto.prossimo = (a.intervallo || 8);
    if (ora - _auto.ultimo < _auto.prossimo) return;
    const altre = pronte.filter((c) => c.id !== S.show.program);
    const next = altre.length ? altre[Math.floor(Math.random() * altre.length)] : pronte[0];
    if (next) {
      comando('take', { cam: next.id, auto: true });
      _auto.ultimo = ora;
      _auto.prossimo = (a.intervallo || 8) * (0.7 + Math.random() * 0.6);
    }
  }
}

let ticker = null;
function avviaTicker(fps) {
  if (ticker) ticker.terminate();
  const codice = 'let t;onmessage=(e)=>{clearInterval(t);t=setInterval(()=>postMessage(0),e.data)}';
  ticker = new Worker(URL.createObjectURL(new Blob([codice], { type: 'text/javascript' })));
  ticker.onmessage = fotogramma;
  ticker.postMessage(1000 / fps);
}

// ------------------------------------------------------------------ audio (solo MOTORE)

const A = { ctx: null, bus: null, master: null, dest: null, analyserProg: null, bufProg: null };

async function avviaAudio() {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  try { A.ctx = new Ctx({ sampleRate: 48000, latencyHint: 'interactive' }); }
  catch (_) { A.ctx = new Ctx(); }  // alcuni ambienti rifiutano i vincoli
  // Resume ritentato in background: senza audio (headless) non si risolve, ma non blocca.
  const tentaResume = () => { if (A.ctx && A.ctx.state !== 'running') A.ctx.resume().catch(() => {}); };
  tentaResume();
  for (let i = 1; i <= 5; i++) setTimeout(tentaResume, i * 400);
  A.bus = A.ctx.createGain();
  A.master = A.ctx.createGain();
  A.master.gain.value = S.show.audio.master ?? 1;
  A.dest = A.ctx.createMediaStreamDestination();
  A.analyserProg = A.ctx.createAnalyser();
  A.analyserProg.fftSize = 1024;
  A.bufProg = new Float32Array(A.analyserProg.fftSize);
  A.bus.connect(A.master);
  A.master.connect(A.dest);
  A.master.connect(A.analyserProg);
  for (const c of S.cam.values()) collegaAudio(c);
}

function collegaAudio(c) {
  if (!A.ctx || c.audio) return;
  const traccia = c.stream.getAudioTracks()[0];
  if (!traccia) return;
  const src = A.ctx.createMediaStreamSource(new MediaStream([traccia]));
  const gain = A.ctx.createGain();
  gain.gain.value = 0;
  const analyser = A.ctx.createAnalyser();
  analyser.fftSize = 1024;
  src.connect(analyser);
  src.connect(gain);
  gain.connect(A.bus);
  c.audio = { src, gain, analyser, buf: new Float32Array(analyser.fftSize) };
}

function livello(analyser, buf) {
  analyser.getFloatTimeDomainData(buf);
  let somma = 0;
  for (let i = 0; i < buf.length; i++) somma += buf[i] * buf[i];
  const db = 20 * Math.log10(Math.sqrt(somma / buf.length) + 1e-8);
  return clamp((db + 60) / 60, 0, 1);
}

function aggiornaAudio(fTrans) {
  if (!A.ctx) return;
  const t = A.ctx.currentTime;
  const au = S.show.audio;
  const trans = S.show.trans;
  for (const c of S.cam.values()) {
    const lv = c.audio ? livello(c.audio.analyser, c.audio.buf) : 0;
    $('.vu i', c.el).style.width = (lv * 100) + '%';
    const metro = $(`.canale[data-id="${c.id}"] .metro i`);
    if (metro) metro.style.height = (lv * 100) + '%';
    if (!c.audio) continue;
    const ch = au.canali[c.id] || { fader: 1, muto: false };
    let quanto = 1;
    if (au.segue) {
      if (trans) quanto = c.id === trans.to ? fTrans : (c.id === S.show.program ? 1 - fTrans : 0);
      else quanto = c.id === S.show.program ? 1 : 0;
    }
    c.audio.gain.gain.setTargetAtTime(ch.muto ? 0 : ch.fader * quanto, t, 0.03);
  }
  A.master.gain.setTargetAtTime(au.master ?? 1, t, 0.05);
  const m = $('.canale.master .metro i');
  if (m) m.style.height = (livello(A.analyserProg, A.bufProg) * 100) + '%';
}

// ------------------------------------------------------------------ uscita WHIP (solo MOTORE)

async function avviaUscita() {
  if (!ENGINE || S.uscita) return;
  S.uscitaStato = 'connessione';
  const u = S.config.uscita;
  const kbps = Number(u.bitrate_kbps) || 6000;
  try {
    const video = canvasProg.captureStream(Number(u.fps) || 30).getVideoTracks()[0];
    const audio = A.dest ? A.dest.stream.getAudioTracks()[0] : null;
    const pc = new RTCPeerConnection();
    const tv = pc.addTransceiver(video, { direction: 'sendonly' });
    const ta = audio ? pc.addTransceiver(audio, { direction: 'sendonly' }) : null;
    if (tv.setCodecPreferences && window.RTCRtpSender && RTCRtpSender.getCapabilities) {
      const codec = RTCRtpSender.getCapabilities('video').codecs;
      const h264 = codec.filter((x) => x.mimeType === 'video/H264')
        .sort((a, b) => (/packetization-mode=1/.test(b.sdpFmtpLine) ? 1 : 0) - (/packetization-mode=1/.test(a.sdpFmtpLine) ? 1 : 0));
      if (h264.length) tv.setCodecPreferences([...h264, ...codec.filter((x) => x.mimeType !== 'video/H264')]);
    }
    await pc.setLocalDescription(await pc.createOffer());
    await iceCompleto(pc);
    const offerta = parametriFmtp(pc.localDescription.sdp, 'opus/48000', { stereo: 1, 'sprop-stereo': 1 });
    const r = await fetchTimeout(`${baseWebRTC()}/program/whip`, { method: 'POST', headers: { 'Content-Type': 'application/sdp' }, body: offerta }, 6000);
    if (r.status !== 201 && r.status !== 200) throw new Error('WHIP ' + r.status);
    await pc.setRemoteDescription({ type: 'answer', sdp: sdpQualita(await r.text(), kbps) });
    const par = tv.sender.getParameters();
    if (!par.encodings || !par.encodings.length) par.encodings = [{}];
    par.encodings[0].maxBitrate = kbps * 1000;
    par.encodings[0].maxFramerate = Number(u.fps) || 30;
    par.degradationPreference = 'maintain-resolution';
    await tv.sender.setParameters(par).catch(() => {});
    if (ta) { const pa = ta.sender.getParameters(); if (!pa.encodings || !pa.encodings.length) pa.encodings = [{}]; pa.encodings[0].maxBitrate = 128000; await ta.sender.setParameters(pa).catch(() => {}); }
    pc.addEventListener('connectionstatechange', () => {
      if (pc !== S.uscita) return;
      if (pc.connectionState === 'connected') S.uscitaStato = 'attiva';
      if (['failed', 'disconnected', 'closed'].includes(pc.connectionState)) {
        S.uscitaStato = 'errore';
        setTimeout(() => { if (S.uscita === pc) { S.uscita = null; avviaUscita(); } }, 3000);
      }
    });
    S.uscita = pc;
  } catch (e) {
    S.uscitaStato = 'errore';
    setTimeout(() => { if (S.uscitaStato === 'errore') avviaUscita(); }, 4000);
  }
}

function impostaRisoluzione() {
  const u = S.config.uscita;
  canvasProg.width = Number(u.larghezza) || 1920;
  canvasProg.height = Number(u.altezza) || 1080;
}

async function avviaMotore() {
  if (S.avviata) return;
  S.avviata = true;
  impostaRisoluzione();
  try { await avviaAudio(); } catch (e) { console.error('[motore] audio non disponibile:', e); avviso('audio-motore', 'Audio del motore non disponibile: il programma esce senza audio.', 'errore'); }
  avviaTicker(Number(S.config.uscita.fps) || 30);
  await avviaUscita();
}

// ------------------------------------------------------------------ inquadratura (modifica la camera IN ONDA)

const inqTarget = () => inOnda();

function aggiornaPannelloInq() {
  const id = inqTarget();
  const c = S.cam.get(id);
  $('#inq-nome').textContent = c ? c.cfg.nome : '-';
  if (!id) return;
  const cr = cropDi(id);
  $('#inq-zoom').value = cr.zoom;
  $('#inq-x').value = cr.x;
  $('#inq-y').value = cr.y;
  $('#inq-zoom-v').textContent = Number(cr.zoom).toFixed(2) + '×';
  const preset = pref.preset[id] || [];
  $$('.preset [data-preset]').forEach((b) => b.classList.toggle('salvato', !!preset[Number(b.dataset.preset)]));
}

function impostaInq(valori) {
  const id = inqTarget();
  if (!id) return;
  comando('crop', Object.assign({ cam: id }, valori));
}

for (const [sel, asse] of [['#inq-zoom', 'zoom'], ['#inq-x', 'x'], ['#inq-y', 'y']]) {
  $(sel).addEventListener('input', (e) => impostaInq({ [asse]: Number(e.target.value) }));
}
$('#inq-totale').addEventListener('click', () => impostaInq({ zoom: 1, x: 0.5, y: 0.5 }));
$$('.preset [data-preset]').forEach((b) => b.addEventListener('click', () => {
  const id = inqTarget();
  if (!id) return;
  const n = Number(b.dataset.preset);
  pref.preset[id] = pref.preset[id] || [];
  if ($('#inq-memorizza').checked) {
    pref.preset[id][n] = Object.assign({}, cropDi(id));
    $('#inq-memorizza').checked = false;
    salvaPref(); aggiornaPannelloInq();
  } else if (pref.preset[id][n]) {
    impostaInq(pref.preset[id][n]);
  }
}));

// Trascina sul PROGRAMMA per spostare l'inquadratura della camera in onda; rotellina = zoom.
(() => {
  const area = $('#prog-schermo');
  let trascina = null;
  area.addEventListener('pointerdown', (e) => {
    const id = inqTarget();
    if (!id) return;
    trascina = { x: e.clientX, y: e.clientY, inq: Object.assign({}, cropDi(id)) };
    area.setPointerCapture(e.pointerId);
  });
  area.addEventListener('pointermove', (e) => {
    if (!trascina) return;
    const id = inqTarget();
    const z = cropDi(id).zoom;
    const box = area.getBoundingClientRect();
    const dx = (e.clientX - trascina.x) / box.width / z;
    const dy = (e.clientY - trascina.y) / box.height / z;
    impostaInq({ x: clamp(trascina.inq.x - dx, 0, 1), y: clamp(trascina.inq.y - dy, 0, 1) });
  });
  area.addEventListener('pointerup', () => { trascina = null; });
  area.addEventListener('wheel', (e) => {
    const id = inqTarget();
    if (!id) return;
    e.preventDefault();
    impostaInq({ zoom: clamp(cropDi(id).zoom * (e.deltaY < 0 ? 1.06 : 1 / 1.06), 1, 3) });
  }, { passive: false });
})();

// ------------------------------------------------------------------ comandi regia

// Modo transizione: Taglio o Dissolvenza (come lo switcher dell'app).
function aggiornaModoTrans() {
  $$('#modo-trans [data-trans]').forEach((b) => b.classList.toggle('attivo', b.dataset.trans === modoTrans()));
  $('#durata').style.display = modoTrans() === 'dissolvenza' ? '' : 'none';
}
$$('#modo-trans [data-trans]').forEach((b) => b.addEventListener('click', () => {
  pref.modoTrans = b.dataset.trans; salvaPref(); aggiornaModoTrans();
}));
$('#durata').value = String(pref.durata);
$('#durata').addEventListener('change', (e) => { pref.durata = Number(e.target.value); comando('durata', { durata: Number(e.target.value) }); });
aggiornaModoTrans();
$('#audio-segue').addEventListener('change', (e) => comando('audio', { segue: e.target.checked }));
$('#audio-ascolta').checked = pref.ascolta;
$('#audio-ascolta').addEventListener('change', (e) => {
  pref.ascolta = e.target.checked; salvaPref();
  const v = $('#video-programma'); if (v) v.muted = !pref.ascolta;
});

document.addEventListener('keydown', (e) => {
  if (e.target.closest('input, select, textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
  if (!$('#scheda-regia').classList.contains('attiva')) return;
  const cifra = e.code && e.code.startsWith('Digit') ? Number(e.code.slice(5)) : NaN;
  if (cifra >= 1 && cifra <= 9) {
    const c = [...S.cam.values()][cifra - 1];
    if (c) vaInOnda(c.id);
    e.preventDefault();
  } else if (e.code === 'KeyD') {  // D = alterna Taglio/Dissolvenza
    pref.modoTrans = modoTrans() === 'dissolvenza' ? 'taglio' : 'dissolvenza';
    salvaPref(); aggiornaModoTrans(); e.preventDefault();
  }
});

// REC / DIRETTA (operano sul motore: comandabili da qualsiasi dispositivo)
$('#btn-rec').addEventListener('click', async () => {
  const reg = S.stato?.registrazione || {};
  const attiva = reg.programma || reg.iso;
  try {
    if (attiva) await api('/api/registrazione', { programma: false, iso: false });
    else await api('/api/registrazione', { programma: true, iso: pref.recIso || false });
    aggiornaStato();
  } catch (e) { avvisoTemporaneo('Registrazione: ' + e.message); }
});

let confermaLive = null;
$('#btn-live').addEventListener('click', async () => {
  const b = $('#btn-live');
  const attiva = S.stato?.diretta?.attiva;
  if (!attiva && !confermaLive) {
    b.classList.add('conferma'); $('#live-tempo').textContent = '? conferma';
    confermaLive = setTimeout(() => { confermaLive = null; b.classList.remove('conferma'); $('#live-tempo').textContent = ''; }, 3000);
    return;
  }
  clearTimeout(confermaLive); confermaLive = null; b.classList.remove('conferma');
  try { await api('/api/diretta', { attiva: !attiva }); aggiornaStato(); }
  catch (e) { avvisoTemporaneo('Diretta: ' + e.message); }
});

$$('.schede button').forEach((b) => b.addEventListener('click', () => {
  $$('.schede button').forEach((x) => x.classList.toggle('attiva', x === b));
  $$('.scheda').forEach((s) => s.classList.toggle('attiva', s.id === 'scheda-' + b.dataset.scheda));
  if (b.dataset.scheda === 'uscite') caricaRegistrazioni();
  if (b.dataset.scheda === 'camere') caricaControlli();
}));

// ------------------------------------------------------------------ mixer audio

function costruisciMixer() {
  const box = $('#mixer');
  if (!box) return;
  const au = S.show.audio;
  const canali = [...S.cam.values()].map((c) => {
    const ch = au.canali[c.id] || { fader: 1, muto: false };
    return `<div class="canale" data-id="${c.id}"><div class="nome">${esc(c.cfg.nome)}</div><div class="corpo">
      <input type="range" min="0" max="1.5" step="0.01" value="${ch.fader}" data-fader="${c.id}" aria-label="Volume ${esc(c.cfg.nome)}"><div class="metro"><i></i></div></div>
      <button data-muto="${c.id}" class="${ch.muto ? 'muto' : ''}">${ch.muto ? 'Muto' : 'On'}</button></div>`;
  });
  canali.push(`<div class="canale master" data-id="__master"><div class="nome">Programma</div><div class="corpo">
    <input type="range" min="0" max="1.5" step="0.01" value="${au.master ?? 1}" data-fader="__master" aria-label="Volume programma"><div class="metro"><i></i></div></div>
    <button disabled>Master</button></div>`);
  box.innerHTML = canali.join('');
}

function sincronizzaMixer() {
  const au = S.show.audio;
  for (const el of $$('#mixer [data-fader]')) {
    if (document.activeElement === el) continue;
    const id = el.dataset.fader;
    el.value = id === '__master' ? (au.master ?? 1) : (au.canali[id]?.fader ?? 1);
  }
  for (const el of $$('#mixer [data-muto]')) {
    const m = au.canali[el.dataset.muto]?.muto;
    el.classList.toggle('muto', !!m); el.textContent = m ? 'Muto' : 'On';
  }
  $('#audio-segue').checked = au.segue;
}

$('#mixer').addEventListener('input', (e) => {
  const id = e.target.dataset.fader;
  if (!id) return;
  if (id === '__master') comando('audio', { master: Number(e.target.value) });
  else comando('audio', { cam: id, fader: Number(e.target.value) });
});
$('#mixer').addEventListener('click', (e) => {
  const id = e.target.dataset.muto;
  if (!id) return;
  const m = !(S.show.audio.canali[id]?.muto);
  comando('audio', { cam: id, muto: m });
});

// ------------------------------------------------------------------ Scene, Grafiche, Auto-regia

function sincronizzaExtra() {
  // Scene
  const scene = S.show.scene || [];
  const prog = inOnda();
  $('#scene-lista').innerHTML = scene.length
    ? scene.map((sc) => `<div class="scena ${sc.cam === prog ? 'attiva' : ''}" data-id="${sc.id}">
        <button class="scena-nome" data-applica="${sc.id}">${esc(sc.nome)}</button>
        <button class="scena-x" data-elimina="${sc.id}" title="Elimina">×</button></div>`).join('')
    : '<p class="nota">Nessuna scena. Imposta camera e inquadratura come vuoi, poi "Salva scena attuale".</p>';
  // Regista automatico
  const a = S.show.auto || {};
  const gp = $('#genera-puntata');
  if (gp) { gp.classList.toggle('attivo', !!a.attivo); gp.textContent = a.attivo ? '■ Ferma regista' : '▶ Genera puntata'; }
  const rs = $('#regia-stato'); if (rs) rs.textContent = a.attivo ? 'Il regista sta lavorando…' : '';
  $$('#auto-modo [data-modo]').forEach((b) => b.classList.toggle('attivo', b.dataset.modo === (a.modo || 'tempo')));
  $('#auto-int-riga').style.display = (a.modo === 'audio') ? 'none' : '';
  if (document.activeElement !== $('#auto-intervallo')) { $('#auto-intervallo').value = a.intervallo || 8; $('#auto-int-v').textContent = (a.intervallo || 8) + ' s'; }
  const note = $('#regia-note'); if (note && document.activeElement !== note) note.value = a.note || '';
  // Grafiche
  const g = S.show.grafica || {};
  const sinc = (idEl, val) => { const el = $(idEl); if (el && document.activeElement !== el) el.value = val || ''; };
  const sincCk = (idEl, val) => { const el = $(idEl); if (el) el.checked = !!val; };
  sincCk('#g-lower-on', g.lower?.visibile); sinc('#g-lower1', g.lower?.riga1); sinc('#g-lower2', g.lower?.riga2);
  sincCk('#g-logo-on', g.logo?.visibile); sinc('#g-logo-testo', g.logo?.testo);
  sincCk('#g-cd-on', g.countdown?.visibile);
  sincCk('#g-cartello-on', g.cartello?.visibile); sinc('#g-cartello-testo', g.cartello?.testo);
}

// Scene
$('#scena-salva').addEventListener('click', () => {
  const nome = window.prompt('Nome della scena:', 'Scena ' + ((S.show.scene?.length || 0) + 1));
  if (nome !== null) comando('scene_salva', { nome });
});
$('#scene-lista').addEventListener('click', (e) => {
  const ap = e.target.dataset.applica, el = e.target.dataset.elimina;
  if (ap !== undefined) comando('scene_applica', { id: Number(ap) });
  else if (el !== undefined) comando('scene_elimina', { id: Number(el) });
});

// Regista automatico
$('#genera-puntata').addEventListener('click', () => {
  const attivo = !(S.show.auto && S.show.auto.attivo);
  comando('autoregia', { attivo, note: $('#regia-note').value });
});
let _noteTimer = null;
$('#regia-note').addEventListener('input', (e) => {
  clearTimeout(_noteTimer); const v = e.target.value;
  _noteTimer = setTimeout(() => comando('autoregia', { note: v }), 400);
});
$$('#auto-modo [data-modo]').forEach((b) => b.addEventListener('click', () => comando('autoregia', { modo: b.dataset.modo })));
$('#auto-intervallo').addEventListener('input', (e) => { $('#auto-int-v').textContent = e.target.value + ' s'; comando('autoregia', { intervallo: Number(e.target.value) }); });

// Grafiche
$('#g-lower-on').addEventListener('change', (e) => comando('grafica', { sezione: 'lower', visibile: e.target.checked }));
for (const [id, campo] of [['#g-lower1', 'riga1'], ['#g-lower2', 'riga2']]) {
  $(id).addEventListener('input', (e) => comando('grafica', { sezione: 'lower', [campo]: e.target.value }));
}
$('#g-logo-on').addEventListener('change', (e) => comando('grafica', { sezione: 'logo', visibile: e.target.checked }));
$('#g-logo-testo').addEventListener('input', (e) => comando('grafica', { sezione: 'logo', testo: e.target.value }));
$('#g-cartello-on').addEventListener('change', (e) => comando('grafica', { sezione: 'cartello', visibile: e.target.checked }));
$('#g-cartello-testo').addEventListener('input', (e) => comando('grafica', { sezione: 'cartello', testo: e.target.value }));
$('#g-cd-on').addEventListener('change', (e) => comando('grafica', { sezione: 'countdown', visibile: e.target.checked }));
$('#g-cd-start').addEventListener('click', () => {
  const min = Number($('#g-cd-min').value) || 0;
  comando('grafica', { sezione: 'countdown', fine: Math.round(Date.now() / 1000) + min * 60, visibile: true });
});

// ------------------------------------------------------------------ scheda Camere

function ipServer() {
  const ip = S.stato?.ip || [];
  const h = location.hostname;
  if (h && h !== 'localhost' && h !== '127.0.0.1') return h;
  return ip[0] || h;
}
function rigaCopia(etichetta, valore) {
  return `<div><div class="nota">${etichetta}</div><div class="copia"><code title="${esc(valore)}">${esc(valore)}</code><button type="button" data-copia="${esc(valore)}">Copia</button></div></div>`;
}
function disegnaElencoCamere() {
  const ip = ipServer();
  const porte = S.stato?.porte || { rtmp: 1935, srt: 8890 };
  const tutti = S.stato?.ip || [];
  $('#nota-ip').innerHTML = tutti.length > 1
    ? `Questo motore ha più indirizzi (${tutti.map(esc).join(', ')}): usa quello della rete delle camere.`
    : `Indirizzo del motore: <b>${esc(ip)}</b>`;
  $('#elenco-camere').innerHTML = S.config.camere.map((c, i) => `
    <div class="camera" data-i="${i}">
      <label>Nome <input type="text" data-campo="nome" value="${esc(c.nome)}"></label>
      <label>IP della camera (facoltativo) <input type="text" data-campo="ip" value="${esc(c.ip)}" placeholder="192.168.1.50"></label>
      <label>Come arriva il video
        <select data-campo="modo">
          <option value="invio" ${c.modo !== 'prelievo' ? 'selected' : ''}>La camera invia (RTMP o SRT)</option>
          <option value="prelievo" ${c.modo === 'prelievo' ? 'selected' : ''}>Lo prendo io da un indirizzo</option>
        </select>
      </label>
      <div><div class="stato-cam" data-stato="${esc(c.id)}">-</div><button type="button" data-rimuovi="${i}">Rimuovi</button></div>
      <div class="indirizzi">
        ${c.modo === 'prelievo'
          ? `<label>Indirizzo da cui prendere il video <input type="text" data-campo="url_prelievo" value="${esc(c.url_prelievo)}" placeholder="srt://192.168.1.50:9710"></label>`
          : rigaCopia('RTMP: server', `rtmp://${ip}:${porte.rtmp}/live`) + rigaCopia('RTMP: chiave', c.id)
            + rigaCopia('SRT: indirizzo completo', `srt://${ip}:${porte.srt}?streamid=publish:live/${c.id}`)}
      </div>
    </div>`).join('');
  aggiornaStatoCamere();
}
function leggiElencoCamere() {
  return $$('#elenco-camere .camera').map((riga) => {
    const i = Number(riga.dataset.i);
    const c = Object.assign({}, S.config.camere[i]);
    $$('[data-campo]', riga).forEach((el) => { c[el.dataset.campo] = el.value.trim(); });
    return c;
  });
}
$('#elenco-camere').addEventListener('click', (e) => {
  const copia = e.target.dataset.copia;
  if (copia !== undefined) {
    navigator.clipboard?.writeText(copia).then(() => { e.target.textContent = 'Copiato'; setTimeout(() => { e.target.textContent = 'Copia'; }, 1200); })
      .catch(() => window.prompt('Copia questo indirizzo:', copia));
  }
  const rim = e.target.dataset.rimuovi;
  if (rim !== undefined) { S.config.camere = leggiElencoCamere(); S.config.camere.splice(Number(rim), 1); disegnaElencoCamere(); }
});
$('#elenco-camere').addEventListener('change', (e) => {
  if (e.target.dataset.campo === 'modo') { S.config.camere = leggiElencoCamere(); disegnaElencoCamere(); }
});
$('#cam-aggiungi').addEventListener('click', () => {
  S.config.camere = leggiElencoCamere();
  let n = S.config.camere.length + 1;
  while (S.config.camere.some((c) => c.id === 'cam' + n)) n++;
  S.config.camere.push({ id: 'cam' + n, nome: 'Mevo ' + n, ip: '', modo: 'invio', url_prelievo: '' });
  disegnaElencoCamere();
});
$('#cam-salva').addEventListener('click', async () => {
  try {
    const r = await api('/api/config', { camere: leggiElencoCamere() });
    S.config = r.config; ricostruisciCamere(); disegnaElencoCamere();
    avvisoTemporaneo('Camere salvate.' + (r.media_riavviato ? ' Il motore video si sta riavviando.' : ''), '');
  } catch (e) { avvisoTemporaneo('Salvataggio: ' + e.message); }
});
function aggiornaStatoCamere() {
  for (const st of S.stato?.camere || []) {
    const el = $(`[data-stato="${st.id}"]`);
    if (!el) continue;
    el.classList.toggle('ok', st.pronta);
    el.textContent = st.pronta ? `In onda · ${st.tracce.join(', ')} · ${st.kbps} kbps` : 'Nessun segnale';
  }
}

// ------------------------------------------------------------------ Controlli camera (impostazioni Mevo)
// Schema dei controlli: nomi campo reali di Mevo Studio (CameraSettingsFieldNames).
// I valori sono "desiderati": verranno inviati alle camere appena il protocollo nativo e' pronto.
const CONTROLLI = [
  { titolo: 'Esposizione', campi: [
    { campo: 'exposure_mode', etichetta: 'Esposizione', tipo: 'select', opzioni: [['auto', 'Automatica'], ['manual', 'Manuale']], def: 'auto' },
    { campo: 'ev_correction', etichetta: 'Compensazione EV', tipo: 'range', min: -2, max: 2, step: 0.3, def: 0, unita: ' EV' },
    { campo: 'iso_limit', etichetta: 'ISO massimo', tipo: 'select', opzioni: [[0, 'Auto'], [100, '100'], [200, '200'], [400, '400'], [800, '800'], [1600, '1600'], [3200, '3200']], def: 0 },
    { campo: 'shutter_speed', etichetta: 'Tempo di posa', tipo: 'select', opzioni: [[0, 'Auto'], ['1/30', '1/30'], ['1/50', '1/50'], ['1/60', '1/60'], ['1/120', '1/120'], ['1/250', '1/250'], ['1/500', '1/500']], def: 0 },
    { campo: 'ae_metering_mode', etichetta: 'Lettura esposizione', tipo: 'select', opzioni: [['matrix', 'Media'], ['center', 'Centrale'], ['spot', 'Spot']], def: 'center' },
    { campo: 'hdr', etichetta: 'HDR', tipo: 'switch', def: false },
    { campo: 'anti-flicker', etichetta: 'Anti-sfarfallio', tipo: 'select', opzioni: [['auto', 'Auto'], ['50', '50 Hz'], ['60', '60 Hz']], def: 'auto' },
  ] },
  { titolo: 'Colore', campi: [
    { campo: 'white_balance_preset', etichetta: 'Bilanciamento bianco', tipo: 'select', opzioni: [['auto', 'Automatico'], ['daylight', 'Luce diurna'], ['cloudy', 'Nuvoloso'], ['tungsten', 'Tungsteno'], ['fluorescent', 'Fluorescente'], ['manual', 'Manuale']], def: 'auto' },
    { campo: 'white_balance_color_temp', etichetta: 'Temperatura colore', tipo: 'range', min: 2800, max: 7500, step: 100, def: 5600, unita: ' K' },
    { campo: 'brightness_level', etichetta: 'Luminosità', tipo: 'range', min: -100, max: 100, step: 1, def: 0 },
    { campo: 'contrast_level', etichetta: 'Contrasto', tipo: 'range', min: -100, max: 100, step: 1, def: 0 },
    { campo: 'saturation_level', etichetta: 'Saturazione', tipo: 'range', min: -100, max: 100, step: 1, def: 0 },
    { campo: 'sharpness_level', etichetta: 'Nitidezza', tipo: 'range', min: -100, max: 100, step: 1, def: 0 },
    { campo: 'hue_level', etichetta: 'Tinta', tipo: 'range', min: -100, max: 100, step: 1, def: 0 },
  ] },
  { titolo: 'Immagine', campi: [
    { campo: 'image_stabilization_enabled', etichetta: 'Stabilizzazione', tipo: 'switch', def: false },
    { campo: 'flip_video', etichetta: 'Ribalta (sottosopra)', tipo: 'switch', def: false },
    { campo: 'digital_effect', etichetta: 'Effetto', tipo: 'select', opzioni: [['none', 'Nessuno'], ['bw', 'Bianco e nero'], ['vivid', 'Vivido']], def: 'none' },
  ] },
  { titolo: 'Audio', campi: [
    { campo: 'audio_enhancement_enabled', etichetta: 'Miglioramento audio', tipo: 'switch', def: true },
    { campo: 'sound_preset', etichetta: 'Preset audio', tipo: 'select', opzioni: [['speech', 'Parlato'], ['music', 'Musica']], def: 'speech' },
    { campo: 'mic_pre_amp_gain', etichetta: 'Guadagno microfono', tipo: 'range', min: 0, max: 100, step: 1, def: 50, unita: ' %' },
    { campo: 'sound_noise_reduction', etichetta: 'Riduzione rumore', tipo: 'switch', def: true },
    { campo: 'audio_bitrate_kbps', etichetta: 'Bitrate audio', tipo: 'select', opzioni: [[128, '128 kbps'], [192, '192 kbps'], [256, '256 kbps']], def: 128 },
  ] },
];
const _campoById = {};
for (const g of CONTROLLI) for (const c of g.campi) _campoById[c.campo] = c;

let _ctrlSel = null;
const _ctrlStato = { collegata: false, motivo: '', impostazioni: {} };

async function caricaControlli() {
  try {
    const r = await api('/api/camera-settings');
    _ctrlStato.collegata = !!r.collegata; _ctrlStato.motivo = r.motivo || ''; _ctrlStato.impostazioni = r.impostazioni || {};
  } catch (e) { /* ignora */ }
  renderControlli();
}

function valCampo(cam, campo) {
  const d = _ctrlStato.impostazioni[cam] || {};
  return (campo in d) ? d[campo] : _campoById[campo].def;
}

function renderControlli() {
  const cams = (S.config && S.config.camere) || [];
  const cont = $('#camera-controlli'); if (!cont) return;
  if (!cams.length) { cont.innerHTML = '<p class="nota">Aggiungi prima una camera.</p>'; $('#controlli-cam').innerHTML = ''; return; }
  if (!_ctrlSel || !cams.some((c) => c.id === _ctrlSel)) _ctrlSel = cams[0].id;
  $('#controlli-stato').innerHTML = _ctrlStato.collegata ? 'Camere collegate.' : esc(_ctrlStato.motivo || 'Protocollo camere in sviluppo.');
  $('#controlli-cam').innerHTML = cams.map((c) => `<button data-ctrlcam="${esc(c.id)}" class="${c.id === _ctrlSel ? 'attivo' : ''}">${esc(c.nome)}</button>`).join('');
  cont.innerHTML = CONTROLLI.map((g) => `<div class="controlli-gruppo"><h4>${g.titolo}</h4>${g.campi.map((c) => rigaControllo(c, _ctrlSel)).join('')}</div>`).join('');
  aggiornaAnteprimaControlli();
}

// Anteprima dell'effetto sulla camera selezionata: filtri CSS live sul suo video.
function _numImp(v, d) { const n = Number(v); return Number.isFinite(n) ? n : d; }
function aggiornaFiltroAnteprima() {
  const v = $('#ctrl-anteprima'); if (!v) return;
  const imp = _ctrlStato.impostazioni[_ctrlSel] || {};
  const g = (k, d) => _numImp(imp[k], d);
  const b = (1 + g('brightness_level', 0) / 100) * (1 + g('ev_correction', 0) * 0.12);
  const c = 1 + g('contrast_level', 0) / 100;
  const s = 1 + g('saturation_level', 0) / 100;
  const h = g('hue_level', 0) * 1.8;
  v.style.filter = `brightness(${clamp(b, 0, 3).toFixed(3)}) contrast(${clamp(c, 0, 3).toFixed(3)}) saturate(${clamp(s, 0, 3).toFixed(3)}) hue-rotate(${h.toFixed(0)}deg)`;
  const tint = $('#ctrl-tint');
  if (tint) {
    const manuale = String(imp.white_balance_preset || '') === 'manual';
    const d = (g('white_balance_color_temp', 5600) - 5600) / 2000;
    if (manuale && Math.abs(d) > 0.02) {
      const o = Math.min(0.4, Math.abs(d) * 0.32);
      tint.style.background = d > 0 ? `rgba(255,150,40,${o})` : `rgba(60,140,255,${o})`;
      tint.style.opacity = '1';
    } else tint.style.opacity = '0';
  }
}
function aggiornaAnteprimaControlli() {
  const v = $('#ctrl-anteprima'); if (!v) return;
  const c = S.cam.get(_ctrlSel);
  const nome = $('#ctrl-anteprima-nome'); if (nome) nome.textContent = (c && c.cfg.nome) || '-';
  const pronta = c && c.video && c.video.readyState >= 2 && c.video.videoWidth > 0;
  const attesa = $('#ctrl-anteprima-attesa'); if (attesa) attesa.style.display = pronta ? 'none' : '';
  if (c && c.stream && v.srcObject !== c.stream) { v.srcObject = c.stream; v.play().catch(() => {}); }
  if (!c) v.srcObject = null;
  aggiornaFiltroAnteprima();
}

function rigaControllo(c, cam) {
  const v = valCampo(cam, c.campo);
  if (c.tipo === 'switch') {
    return `<label class="spunta ctrl-riga"><input type="checkbox" data-campo="${c.campo}" ${v ? 'checked' : ''}> ${esc(c.etichetta)}</label>`;
  }
  if (c.tipo === 'select') {
    return `<label class="ctrl-riga">${esc(c.etichetta)}<select data-campo="${c.campo}">${c.opzioni.map(([val, t]) => `<option value="${esc(val)}" ${String(val) === String(v) ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select></label>`;
  }
  return `<label class="cursore ctrl-riga">${esc(c.etichetta)}<input type="range" data-campo="${c.campo}" min="${c.min}" max="${c.max}" step="${c.step}" value="${v}"><output>${v}${c.unita || ''}</output></label>`;
}

function impostaControllo(campo, valore) {
  const d = _ctrlStato.impostazioni[_ctrlSel] || (_ctrlStato.impostazioni[_ctrlSel] = {});
  d[campo] = valore;
  comandoCamera({ [campo]: valore });
}
let _ctrlTimer = null, _ctrlCoda = {};
function comandoCamera(parziale) {
  Object.assign(_ctrlCoda, parziale);
  clearTimeout(_ctrlTimer);
  const cam = _ctrlSel;
  _ctrlTimer = setTimeout(async () => {
    const imp = _ctrlCoda; _ctrlCoda = {};
    try { await api('/api/camera-settings', { cam, impostazioni: imp }); } catch (e) { /* ignora */ }
  }, 250);
}

$('#controlli-cam').addEventListener('click', (e) => {
  const id = e.target.dataset.ctrlcam;
  if (id) { _ctrlSel = id; renderControlli(); }
});
$('#camera-controlli').addEventListener('input', (e) => {
  const campo = e.target.dataset.campo;
  if (!campo) return;
  const c = _campoById[campo];
  let v;
  if (c.tipo === 'switch') v = e.target.checked;
  else if (c.tipo === 'range') { v = Number(e.target.value); const out = e.target.parentElement.querySelector('output'); if (out) out.textContent = v + (c.unita || ''); }
  else v = e.target.value;
  impostaControllo(campo, v);
  aggiornaFiltroAnteprima();
});

// Aggiustamento automatico: analizza la LUCE REALE del video della camera e imposta i valori migliori.
$('#controlli-auto').addEventListener('click', () => {
  const r = calcolaAggiustamento(_ctrlSel);
  if (!r) { avvisoTemporaneo('Non vedo ancora il video di questa camera: collegala prima.', ''); return; }
  const d = _ctrlStato.impostazioni[_ctrlSel] || (_ctrlStato.impostazioni[_ctrlSel] = {});
  Object.assign(d, r.impostazioni);
  renderControlli();
  comandoCamera(r.impostazioni);
  avvisoTemporaneo('Aggiustamento automatico — ' + r.descrizione, '');
});

function calcolaAggiustamento(cam) {
  const c = S.cam.get(cam);
  if (!c || !c.video || c.video.readyState < 2 || !c.video.videoWidth) return null;
  const cv = document.createElement('canvas'); cv.width = 64; cv.height = 36;
  const cx = cv.getContext('2d');
  try { cx.drawImage(c.video, 0, 0, 64, 36); } catch (_) { return null; }
  let dati; try { dati = cx.getImageData(0, 0, 64, 36).data; } catch (_) { return null; }
  let sr = 0, sg = 0, sb = 0, sl = 0, n = 0;
  for (let i = 0; i < dati.length; i += 4) {
    const R = dati[i], G = dati[i + 1], B = dati[i + 2];
    sr += R; sg += G; sb += B; sl += 0.299 * R + 0.587 * G + 0.114 * B; n++;
  }
  const lum = sl / n, mr = sr / n, mb = sb / n;
  const imp = { exposure_mode: 'auto', ae_metering_mode: 'center' };
  let ev = clamp((120 - lum) / 45, -2, 2); ev = Math.round(ev / 0.3) * 0.3;
  imp.ev_correction = ev;
  imp.iso_limit = lum < 70 ? 1600 : (lum < 100 ? 800 : 0);
  const caldo = mr - mb;  // dominante: >0 caldo, <0 freddo
  if (Math.abs(caldo) > 18) {
    imp.white_balance_preset = 'manual';
    imp.white_balance_color_temp = clamp(Math.round(5600 + caldo * 40), 2800, 7500);
  } else {
    imp.white_balance_preset = 'auto';
  }
  imp.contrast_level = 6; imp.saturation_level = 10; imp.sharpness_level = 4;
  imp.audio_enhancement_enabled = true; imp.sound_noise_reduction = true;
  const luce = lum < 70 ? 'scarsa' : (lum > 160 ? 'molto forte' : 'buona');
  const desc = `luce ${luce} (${Math.round(lum)}) → EV ${ev >= 0 ? '+' : ''}${ev.toFixed(1)}, ISO ${imp.iso_limit || 'auto'}, bianco ${imp.white_balance_preset === 'manual' ? imp.white_balance_color_temp + 'K' : 'auto'}`;
  return { impostazioni: imp, descrizione: desc };
}

// ------------------------------------------------------------------ scheda Uscite

function disegnaUscite() {
  const u = S.config.uscita;
  $('#out-ris').value = `${u.larghezza}x${u.altezza}`;
  $('#out-fps').value = String(u.fps);
  $('#out-kbps').value = u.bitrate_kbps;
  $('#dir-url').value = S.config.diretta.url || '';
  $('#dir-chiave').value = S.config.diretta.chiave || '';
  $('#opt-audio').checked = !!S.config.audio_per_browser;
  $('#opt-video').checked = !!S.config.transcodifica_video;
  $('#rec-programma').checked = true;
  $('#rec-iso').checked = !!pref.recIso;
}
$('#rec-iso').addEventListener('change', (e) => { pref.recIso = e.target.checked; salvaPref(); });
$('#out-salva').addEventListener('click', async () => {
  const [w, h] = $('#out-ris').value.split('x').map(Number);
  const nuova = {
    uscita: { larghezza: w, altezza: h, fps: Number($('#out-fps').value), bitrate_kbps: Number($('#out-kbps').value) || 6000 },
    diretta: { url: $('#dir-url').value.trim(), chiave: $('#dir-chiave').value.trim() },
    audio_per_browser: $('#opt-audio').checked, transcodifica_video: $('#opt-video').checked,
  };
  try {
    const r = await api('/api/config', nuova);
    const cambiaUscita = JSON.stringify(r.config.uscita) !== JSON.stringify(S.config.uscita);
    S.config = r.config;
    if (ENGINE && S.avviata && cambiaUscita) { impostaRisoluzione(); avviaTicker(Number(S.config.uscita.fps) || 30); if (S.uscita) { S.uscita.close(); S.uscita = null; } await avviaUscita(); }
    avvisoTemporaneo('Impostazioni salvate.' + (r.media_riavviato ? ' Il motore video si sta riavviando.' : ''), '');
  } catch (e) { avvisoTemporaneo('Salvataggio: ' + e.message); }
});
async function caricaRegistrazioni() {
  try {
    const r = await api('/api/registrazioni');
    $('#rec-elenco').innerHTML = r.file.length
      ? `<table class="tabella"><tr><th>File</th><th>MB</th><th>Data</th></tr>${r.file.map((f) =>
        `<tr><td><a href="/registrazioni/${f.file.split('/').map(encodeURIComponent).join('/')}">${esc(f.file)}</a></td><td>${f.mb}</td><td class="piccolo">${esc(f.data)}</td></tr>`).join('')}</table>`
      : '<p class="nota">Nessuna registrazione.</p>';
  } catch (e) { $('#rec-elenco').textContent = e.message; }
}
$('#rec-aggiorna').addEventListener('click', caricaRegistrazioni);
$('#rec-apri').addEventListener('click', () => api('/api/apri-registrazioni', {}).catch((e) => avvisoTemporaneo(e.message)));
$('#opt-riavvia').addEventListener('click', () => api('/api/riavvia-media', {}).then(() => avvisoTemporaneo('Motore video riavviato.', '')).catch((e) => avvisoTemporaneo(e.message)));
$('#opt-log').addEventListener('click', async () => {
  const pre = $('#log-media');
  pre.hidden = !pre.hidden;
  if (!pre.hidden) { const r = await api('/api/log'); pre.textContent = r.mediamtx.join('\n') + (r.diretta.length ? '\n--- diretta ---\n' + r.diretta.join('\n') : ''); pre.scrollTop = pre.scrollHeight; }
});

// ------------------------------------------------------------------ scheda Scansione

let pollScan = null;
$('#scan-avvia').addEventListener('click', async () => {
  const ip = $('#scan-ip').value.split(/[,\s]+/).filter(Boolean);
  try {
    await api('/api/scansione', { ip_camere: ip, approfondita: $('#scan-approfondita').checked });
    $('#scan-avvia').disabled = true; $('#scan-scarica').hidden = true;
    clearInterval(pollScan); pollScan = setInterval(aggiornaScansione, 1000);
  } catch (e) { avvisoTemporaneo('Scansione: ' + e.message); }
});
async function aggiornaScansione() {
  const r = await api('/api/scansione').catch(() => null);
  if (!r) return;
  $('#scan-barra').style.width = r.progresso + '%';
  $('#scan-fase').textContent = r.fase || '';
  $('#scan-log').textContent = (r.log || []).join('\n');
  if (r.stato !== 'in corso') { clearInterval(pollScan); $('#scan-avvia').disabled = false; if (r.report) mostraReport(r.report); }
}
function mostraReport(rep) {
  $('#scan-scarica').hidden = false; $('#scan-risultati').hidden = false;
  const righe = (rep.host || []).map((h) => `<tr class="${h.sembra_mevo ? 'mevo' : ''}">
    <td>${esc(h.ip)}${h.e_questo_computer ? ' <span class="nota">(motore)</span>' : ''}</td>
    <td class="piccolo">${esc(h.mac || '')}</td><td>${(h.nomi || []).map(esc).join('<br>')}</td>
    <td>${(h.porte_aperte || []).join(', ')}</td><td>${h.sembra_mevo ? '<b>probabile Mevo</b>' : ''}</td></tr>`).join('');
  $('#scan-host').innerHTML = `<table class="tabella"><tr><th>IP</th><th>MAC</th><th>Nomi</th><th>Porte TCP aperte</th><th></th></tr>${righe || '<tr><td colspan="5">Nessun dispositivo.</td></tr>'}</table>`;
  const servizi = rep.mdns?.servizi || [];
  $('#scan-mdns').innerHTML = servizi.length
    ? `<table class="tabella"><tr><th>Tipo</th><th>Istanza</th><th>IP:porta</th><th>TXT</th></tr>${servizi.map((s) =>
      `<tr><td>${esc(s.tipo)}</td><td>${esc(s.istanza)}</td><td>${esc((s.ip || []).join(', '))}:${esc(s.porta ?? '')}</td><td class="piccolo">${(s.txt || []).map(esc).join('<br>')}</td></tr>`).join('')}</table>`
    : '<p class="nota">Nessun servizio Bonjour trovato.</p>';
}

// ------------------------------------------------------------------ stato periodico + show

async function aggiornaStato() {
  let st;
  const q = new URLSearchParams({ me: MIO_ID, nome: nomeDispositivo(), attivo: ENGINE ? '1' : '0' });
  if (S.prendiControllo) { q.set('prendi', '1'); S.prendiControllo = false; }
  try { st = await api('/api/stato?' + q.toString()); }
  catch (e) { avviso('server', 'Il motore non risponde. È ancora acceso sul Mac?', 'errore'); return; }
  avviso('server', '');
  S.stato = st;
  controllaRiavvio(st.avvio);

  $('#spia-media').className = 'spia ' + (st.mediamtx.api ? 'ok' : 'ko');
  $('#spia-ffmpeg').className = 'spia ' + (st.ffmpeg ? 'ok' : 'attesa');
  const usc = st.programma.pronto ? 'ok' : 'attesa';
  $('#spia-uscita').className = 'spia ' + usc;

  avviso('mediamtx', st.mediamtx.errore ? esc(st.mediamtx.errore) : (!st.mediamtx.attivo ? 'Il motore video (MediaMTX) non è attivo.' : ''), 'errore');
  avviso('ffmpeg', st.ffmpeg ? '' : 'ffmpeg non trovato sul motore: niente audio nel browser e niente diretta.');
  avviso('diretta', st.diretta.errore ? esc(st.diretta.errore) : '', 'errore');
  if (st.motore && st.motore.errore) avviso('motore', 'Motore: ' + esc(st.motore.errore), 'errore');
  else if (!ENGINE && !st.programma.pronto) avviso('motore', 'Il motore non sta ancora producendo il programma. Controlla che sia acceso e abbia le camere.');
  else avviso('motore', '');
  avviso('prog-audio', (st.programma.pronto && !st.programma.audio) ? 'Il programma esce senza audio: il motore non riesce a produrlo. Tieni aperta la finestra del motore sul Mac e verifica ffmpeg.' : '', 'errore');

  const reg = st.registrazione;
  const recAttiva = reg.programma || reg.iso;
  $('#btn-rec').classList.toggle('attivo', recAttiva);
  $('#rec-tempo').textContent = recAttiva ? durata(reg.da_secondi) : '';
  const live = st.diretta.attiva;
  $('#btn-live').classList.toggle('attivo', live);
  if (!confermaLive) $('#live-tempo').textContent = live ? durata(st.diretta.da_secondi) : '';
  // Badge sovrimpressi sul programma (stile app)
  $('#badge-onair').hidden = !st.programma.pronto;
  $('#badge-rec').hidden = !recAttiva;
  $('#rec-tempo2').textContent = recAttiva ? durata(reg.da_secondi) : '';
  $('#badge-live').hidden = !live;
  $('#live-tempo2').textContent = live ? durata(st.diretta.da_secondi) : '';

  for (const s of st.camere) {
    const c = S.cam.get(s.id);
    if (!c) continue;
    $('.kbps', c.el).textContent = s.pronta ? `${s.kbps} kbps` : 'offline';
    $('.attesa', c.el).textContent = s.pronta ? 'Collegamento…' : 'In attesa del segnale.';
  }
  aggiornaStatoCamere();
  gestisciConnessioni();
  if (!ENGINE) connettiProgramma();
  if ($('#scheda-camere') && $('#scheda-camere').classList.contains('attiva')) aggiornaAnteprimaControlli();
}

async function aggiornaShow() {
  try {
    const st = await api('/api/show');
    if (st.seq !== S.show.seq) applicaShow(st);
    else { S.show.trans = st.trans; S.show.program = st.program; S.show.preview = st.preview; }
  } catch (e) { /* riprovo */ }
}

document.addEventListener('visibilitychange', () => {
  if (ENGINE) return;
});

// ------------------------------------------------------------------ avvio

(async function inizio() {
  try { S.config = await api('/api/config'); }
  catch (e) { avviso('server', 'Impossibile leggere la configurazione dal motore.', 'errore'); return; }

  applicaShow(await api('/api/show').catch(() => SHOW0));
  ricostruisciCamere();
  await aggiornaStato();
  disegnaElencoCamere();
  disegnaUscite();
  caricaControlli();
  avviaTicker(30);  // ciclo di disegno (anteprima locale; nel motore anche il programma)

  if (ENGINE) await avviaMotore();  // l'auto-regia gira dentro fotogramma()
  else { const v = $('#video-programma'); if (v) { v.hidden = false; v.muted = !pref.ascolta; } }

  setInterval(aggiornaStato, 1000);
  setInterval(aggiornaShow, 250);
  const r = await api('/api/scansione').catch(() => null);
  if (r && r.report) mostraReport(r.report);
  if (r && r.stato === 'in corso') { $('#scan-avvia').disabled = true; pollScan = setInterval(aggiornaScansione, 1000); }
})();
