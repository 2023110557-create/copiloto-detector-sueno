const $ = id => document.getElementById(id);
const v = $('v'), o = $('o'), ctx = o.getContext('2d'), cap = document.createElement('canvas');
let run = false, stream = null, sonido = true, ac = null, nPrev = 0, ultPitido = 0;
let inicioAlarma = null, motivoAlarma = null, silencioHasta = 0, fallos = 0, wake = null;
const ALARMA_MAX_S = 8;  // la alarma suena como máximo esto por cada episodio
const sleep = ms => new Promise(r => setTimeout(r, ms));
const NIVEL = ['Conductor atento', 'Precaución: señales de fatiga', 'Alerta: riesgo alto'];
const EVT = { MICROSUENO: ['Microsueño', 'r'], DISTRACCION: ['Distracción', 'r'], BOSTEZO: ['Bostezo', 'a'] };

function msg(t, err) { $('msg').textContent = t; $('msg').className = err ? 'err' : ''; }

function pitar(hz, ms) {
  if (!sonido || !ac) return;
  const osc = ac.createOscillator(), g = ac.createGain();
  osc.type = 'square'; osc.frequency.value = hz; g.gain.value = .07;
  osc.connect(g).connect(ac.destination); osc.start(); osc.stop(ac.currentTime + ms / 1000);
}

let sid = 0, modoVideo = false, ultimo = null, conf = 0.4, seg = 0, eventosSesion = [];

function detener() {
  run = false; sid++; pantallaActiva(false);
  if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
  v.pause(); v.srcObject = null; v.removeAttribute('src'); v.load(); v.controls = false;
  ctx.clearRect(0, 0, o.width, o.height); $('marco').classList.remove('on');
}
function enEspera() {
  pintarNivel(0, 0, false); $('chip').textContent = 'En espera'; $('nivel').textContent = 'Sin señal';
  $('banner').classList.remove('show'); document.title = 'CoPiloto · Vigilancia de fatiga';
}
async function reiniciarTodo() {
  await fetch('/reiniciar', { method: 'POST' });
  $('log').innerHTML = '<li class="vacio">Aquí aparecerán los incidentes.</li>'; ultimo = null;
  eventosSesion = []; seg = 0; $('reloj').textContent = '00:00';
}

async function encender() {
  detener(); modoVideo = false;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720, facingMode: 'user' } });
  } catch (e) { msg('No se pudo abrir la cámara. Permite el acceso en el navegador y usa http://127.0.0.1:5000.', true); return; }
  await reiniciarTodo();
  v.srcObject = stream; await v.play();
  ac = ac || new AudioContext(); run = true; pantallaActiva(true);
  $('marco').classList.add('on'); $('bCam').textContent = 'Apagar cámara'; msg('Vigilando al conductor.');
  bucle();
}
function apagar() { detener(); $('bCam').textContent = 'Encender cámara'; enEspera(); msg('Cámara apagada.'); }

async function cargarVideo(f) {
  if (!f) return;
  detener(); modoVideo = true; $('bCam').textContent = 'Encender cámara';
  ac = ac || new AudioContext(); await reiniciarTodo(); enEspera();
  v.muted = true; v.src = URL.createObjectURL(f); v.controls = true;
  await new Promise(r => v.onloadedmetadata = r);
  $('marco').classList.add('on'); run = true; msg('Analizando el video: ' + f.name);
  await v.play(); bucle();
}
function finVideo() {
  run = false;
  const u = ultimo; msg(u ? `Video terminado. Resultado: ${u.total_micro} microsueños, ${u.total_dist} distracciones y ${u.bostezos} bostezos.` : 'Video terminado.');
}

async function bucle() {
  const id = ++sid;
  while (run && id === sid) {
    if (modoVideo) {
      if (v.ended) { finVideo(); return; }
      if (v.paused) { await sleep(150); continue; }
    }
    const t0 = performance.now();
    try {
      cap.width = 640; cap.height = Math.round(640 * v.videoHeight / v.videoWidth);
      cap.getContext('2d').drawImage(v, 0, 0, cap.width, cap.height);
      const blob = await new Promise(r => cap.toBlob(r, 'image/jpeg', .7));
      const fd = new FormData(); fd.append('frame', blob, 'f.jpg'); fd.append('conf', conf);
      const r = await fetch('/analizar', { method: 'POST', body: fd });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Error del servidor');
      if (run && id === sid) { if (fallos) msg('Conexión recuperada.'); fallos = 0; ultimo = d; pintar(d); }
    } catch (e) {
      fallos++; msg('Se perdió la conexión con el servidor (' + e.message + '). Reintentando…', true);
      if (fallos >= 3) { const b = $('banner'); b.textContent = 'Sin conexión con el servidor: la vigilancia NO está activa'; b.classList.add('show'); pitar(600, 400); }
      await sleep(1200);
    }
    const resto = 60 - (performance.now() - t0); if (resto > 0) await sleep(resto);
  }
}

let vista = 'cajas';  
const VISTAS = { hud: 'HUD', malla: 'malla', cajas: 'cajas' };
const COLN = ['#3ee6a8', '#ffb52e', '#ff4545'];
const tono = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`; };


function cajas(lista) {
  o.width = v.videoWidth; o.height = v.videoHeight; ctx.clearRect(0, 0, o.width, o.height);
  if (vista === 'cajas') dibujarCajas(lista);
}

function dibujarCajas(lista) {
  const f = Math.max(14, o.width / 55); ctx.font = `500 ${f}px Barlow, sans-serif`; ctx.lineWidth = Math.max(2, o.width / 400);
  lista.forEach(c => {
    const k = c.n.toLowerCase();
    ctx.strokeStyle = ctx.fillStyle = k.startsWith('eye') ? (k.endsWith('close') ? '#ff4545' : '#3ee6a8') : (k === 'mouthopen' ? '#ffb52e' : '#c9bfb3');
    const [x1, y1, x2, y2] = c.b, W = o.width, H = o.height;
    ctx.strokeRect(x1 * W, y1 * H, (x2 - x1) * W, (y2 - y1) * H);
    ctx.fillText(c.n, x1 * W, Math.max(f, y1 * H - 6));
  });
}


const MP = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.3';
let malla = null, mallaProm = null, FL = null, utils = null, tMalla = -1;
const cm = $('m'), ctxM = cm.getContext('2d');

async function cargarMalla() {
  mallaProm = mallaProm || (async () => {
    const mod = await import(MP);
    const { FaceLandmarker, FilesetResolver, DrawingUtils } = mod.default || mod;
    const fs = await FilesetResolver.forVisionTasks(MP + '/wasm');
    malla = await FaceLandmarker.createFromOptions(fs, {
      baseOptions: { modelAssetPath: 'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task', delegate: 'GPU' },
      runningMode: 'VIDEO', numFaces: 1,
    });
    FL = FaceLandmarker; utils = new DrawingUtils(ctxM);
  })();
  return mallaProm;
}

function etiqueta(texto, x, y, color, esc) {
  const h = 26 * esc; ctxM.font = `500 ${Math.max(12, 15 * esc)}px Barlow, sans-serif`; ctxM.textBaseline = 'middle';
  const w = ctxM.measureText(texto).width + 28 * esc;
  x = Math.min(Math.max(4, x), cm.width - w - 4); y = Math.min(Math.max(4, y), cm.height - h - 4);
  ctxM.fillStyle = 'rgba(12,9,8,.72)'; ctxM.beginPath(); ctxM.roundRect(x, y, w, h, 8 * esc); ctxM.fill();
  ctxM.fillStyle = color; ctxM.beginPath(); ctxM.arc(x + 11 * esc, y + h / 2, 3.5 * esc, 0, 7); ctxM.fill();
  ctxM.fillStyle = '#f4ece1'; ctxM.fillText(texto, x + 21 * esc, y + h / 2 + 1);
}


function marcoHud(p, col, esc, L, ojo, boca) {
  const W = cm.width, H = cm.height; let x1 = 1, y1 = 1, x2 = 0, y2 = 0;
  for (const q of p) { if (q.x < x1) x1 = q.x; if (q.x > x2) x2 = q.x; if (q.y < y1) y1 = q.y; if (q.y > y2) y2 = q.y; }
  const bw = (x2 - x1) * W, bh = (y2 - y1) * H;
  const X1 = x1 * W - bw * .1, Y1 = y1 * H - bh * .12, X2 = x2 * W + bw * .1, Y2 = y2 * H + bh * .08, l = Math.min(X2 - X1, Y2 - Y1) * .18;
  ctxM.save(); ctxM.strokeStyle = col; ctxM.lineWidth = Math.max(2, 3 * esc); ctxM.lineCap = 'round'; ctxM.shadowColor = col; ctxM.shadowBlur = 8 * esc;
  ctxM.beginPath();
  [[X1, Y1, 1, 1], [X2, Y1, -1, 1], [X1, Y2, 1, -1], [X2, Y2, -1, -1]].forEach(([x, y, sx, sy]) => { ctxM.moveTo(x + sx * l, y); ctxM.lineTo(x, y); ctxM.lineTo(x, y + sy * l); });
  ctxM.stroke(); ctxM.restore();
  const t1 = L.ojos === 'cerrados' ? `Ojos cerrados ${(L.dur_ojos || 0).toFixed(1)} s` : L.ojos === 'abiertos' ? 'Ojos abiertos' : 'Ojos no visibles';
  const t2 = L.boca ? `Boca abierta ${(L.dur_boca || 0).toFixed(1)} s` : 'Boca cerrada';
  etiqueta(t1, X1, Y1 - 32 * esc, ojo, esc); etiqueta(t2, X1, Y2 + 6 * esc, boca, esc);
}

function pintarMalla(r) {
  const L = ultimo || {}, col = COLN[L.nivel || 0], esc = cm.width / 1280;
  const ojo = L.ojos === 'cerrados' ? '#ff4545' : L.ojos === 'abiertos' ? '#3ee6a8' : '#a3978a';
  const boca = L.boca ? '#ffb52e' : '#d9cfc2';
  for (const p of r.faceLandmarks) {
    if (vista === 'malla') {
      utils.drawConnectors(p, FL.FACE_LANDMARKS_TESSELATION, { color: tono(col, .2), lineWidth: 1 });
      utils.drawConnectors(p, FL.FACE_LANDMARKS_FACE_OVAL, { color: tono(col, .85), lineWidth: 1.5 });
    }
    utils.drawConnectors(p, FL.FACE_LANDMARKS_LEFT_EYE, { color: ojo, lineWidth: 1.6 });
    utils.drawConnectors(p, FL.FACE_LANDMARKS_RIGHT_EYE, { color: ojo, lineWidth: 1.6 });
    utils.drawConnectors(p, FL.FACE_LANDMARKS_LIPS, { color: boca, lineWidth: 1.6 });
    [468, 473].forEach(i => { if (p[i]) { ctxM.fillStyle = ojo; ctxM.beginPath(); ctxM.arc(p[i].x * cm.width, p[i].y * cm.height, Math.max(2, 2.6 * esc), 0, 7); ctxM.fill(); } });
    marcoHud(p, col, esc, L, ojo, boca);
  }
}

function bucleMalla() {
  requestAnimationFrame(bucleMalla);
  const activa = vista !== 'cajas' && malla && run && v.readyState >= 2 && !(modoVideo && v.paused);
  if (!activa) { if (cm.width) ctxM.clearRect(0, 0, cm.width, cm.height); return; }
  if (v.currentTime === tMalla) return;            // mismo cuadro: no repetir
  tMalla = v.currentTime;
  if (cm.width !== v.videoWidth) { cm.width = v.videoWidth; cm.height = v.videoHeight; }
  ctxM.clearRect(0, 0, cm.width, cm.height);
  pintarMalla(malla.detectForVideo(v, performance.now()));
}
requestAnimationFrame(bucleMalla);

function precargarMalla() {
  cargarMalla().catch(e => {
    console.error(e); vista = 'cajas'; $('bVista').textContent = 'Vista: cajas';
    msg('No se pudo cargar el detector de cara (necesita internet). Se usan las cajas.', true);
  });
}


function pintarNivel(n, riesgo, activo) {
  document.body.dataset.n = n;
  $('val').style.strokeDasharray = riesgo + ' 100'; $('rn').textContent = Math.round(riesgo);
  $('agu').style.setProperty('--ang', (riesgo * 1.8 - 90) + 'deg');
}

function pintar(d) {
  cajas(d.cajas, d.nivel); pintarNivel(d.nivel, d.riesgo, d.activo);
  $('chip').textContent = ['Normal', 'Precaución', 'Alerta'][d.nivel]; $('nivel').textContent = NIVEL[d.nivel];
  const b = $('banner'); b.classList.toggle('show', d.nivel > 0 && d.motivos.length > 0 || d.nivel === 2);
  b.textContent = d.nivel === 2 ? 'Alerta: ' + (d.motivos[0] || 'riesgo alto').toLowerCase() : d.motivos.length ? 'Precaución: ' + d.motivos[0].toLowerCase() : '';
  document.title = d.nivel === 2 ? 'ALERTA · CoPiloto' : 'CoPiloto · Vigilancia de fatiga';

  const eye = $('eye').style;
  if (!d.activo) { eye.setProperty('--o', .3); eye.setProperty('--op', .4); $('ojoTxt').firstChild.textContent = 'Esperando ver al conductor'; }
  else if (d.ojos === null) { eye.setProperty('--o', .3); eye.setProperty('--op', .4); $('ojoTxt').firstChild.textContent = 'No se ven los ojos (' + d.dur_sin.toFixed(1) + ' s)'; }
  else if (d.ojos === 'cerrados') { eye.setProperty('--o', .06); eye.setProperty('--op', 1); $('ojoTxt').firstChild.textContent = 'Ojos cerrados (' + d.dur_ojos.toFixed(1) + ' s)'; }
  else { eye.setProperty('--o', 1); eye.setProperty('--op', 1); $('ojoTxt').firstChild.textContent = 'Ojos abiertos'; }
  $('bocaTxt').textContent = d.boca ? 'Boca abierta (' + d.dur_boca.toFixed(1) + ' s)' : 'Boca cerrada';

  $('dP').textContent = Math.round(d.perclos * 100) + '%'; $('dB').textContent = d.parpadeos_min;
  $('dY').textContent = d.bostezos; $('dI').textContent = d.total_micro + d.total_dist;
  const h = d.historial, n = h.length;
  $('hist').firstElementChild.setAttribute('points', h.map((y, i) => (i / Math.max(n - 1, 1) * 120).toFixed(1) + ',' + (38 - y / 100 * 36).toFixed(1)).join(' '));

  d.eventos.forEach(e => {
    const m = EVT[e[0]]; if (!m) return;
    eventosSesion.push([new Date().toLocaleTimeString('es-PE'), m[0], e[2].toFixed(1)]);
    const log = $('log'); if (log.firstChild && log.firstChild.className === 'vacio') log.replaceChildren();
    const li = document.createElement('li'); li.className = m[1];
    const t = document.createElement('time'); t.textContent = new Date().toLocaleTimeString('es-PE');
    const s = document.createElement('b'); s.textContent = m[0];
    li.append(s, t); log.prepend(li); while (log.children.length > 30) log.lastChild.remove();
  });

  const ahora = performance.now(), motivo = d.motivos[0] || null, callado = ahora < silencioHasta;
  if (d.nivel < 2) inicioAlarma = motivoAlarma = null;
  else if (motivo !== motivoAlarma || inicioAlarma === null) { inicioAlarma = ahora; motivoAlarma = motivo; }
  if (d.nivel === 2 && !callado && ahora - ultPitido > 800 && ahora - inicioAlarma < ALARMA_MAX_S * 1000) { pitar(1800, 280); ultPitido = ahora; }
  else if (d.nivel === 1 && nPrev === 0 && !callado) pitar(1000, 150);
  nPrev = d.nivel;
}

$('bCam').onclick = () => (run && !modoVideo) ? apagar() : encender();
$('bVid').onclick = () => $('fVid').click();
$('fVid').onchange = e => { cargarVideo(e.target.files[0]); e.target.value = ''; };
$('bSnd').onclick = () => { sonido = !sonido; $('bSnd').textContent = sonido ? 'Sonido activado' : 'Sonido silenciado'; };
$('bRst').onclick = async () => { await reiniciarTodo(); msg('Conteos reiniciados.'); };

async function listarModelos() {
  try {
    const d = await (await fetch('/modelos')).json(), s = $('selModelo'); s.replaceChildren();
    d.modelos.forEach(m => {
      const op = document.createElement('option'); op.value = m.id; op.disabled = !m.disponible;
      op.textContent = m.nombre + (m.disponible ? '' : ' (no encontrado)'); s.appendChild(op);
    });
    s.value = d.actual;
  } catch (e) { msg('No se pudo leer la lista de modelos.', true); }
}
$('selModelo').onchange = async e => {
  const r = await fetch('/modelo', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: e.target.value }) });
  const d = await r.json();
  if (!r.ok) { msg(d.error, true); listarModelos(); return; }
  $('log').innerHTML = '<li class="vacio">Aquí aparecerán los incidentes.</li>';
  eventosSesion = []; seg = 0; msg('Modelo cambiado: ' + d.nombre + '. Los conteos se reiniciaron.');
};
listarModelos();


$('rngConf').oninput = e => { conf = e.target.value / 100; $('outConf').textContent = conf.toFixed(2); };


setInterval(() => {
  if (!run || (modoVideo && v.paused)) return;
  seg++; $('reloj').textContent = String(Math.floor(seg / 60)).padStart(2, '0') + ':' + String(seg % 60).padStart(2, '0');
}, 1000);


$('bFull').onclick = () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else $('marco').requestFullscreen().catch(() => msg('Tu navegador no permitió la pantalla completa.', true));
};


$('bCsv').onclick = () => {
  if (!eventosSesion.length) { msg('Todavía no hay eventos para exportar.', true); return; }
  const csv = 'hora,evento,duracion_s\n' + eventosSesion.map(r => r.join(',')).join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' }));
  a.download = 'eventos_copiloto.csv'; a.click(); URL.revokeObjectURL(a.href);
};


(() => {
  const g = $('ticks'); let h = '';
  for (let i = 0; i <= 100; i += 5) {
    const t = Math.PI * (1 - i / 100), r1 = i % 25 === 0 ? 96 : 100, r2 = 106;
    h += `<line class="${i % 25 === 0 ? 'm' : ''}" x1="${(110 + r1 * Math.cos(t)).toFixed(1)}" y1="${(110 - r1 * Math.sin(t)).toFixed(1)}" x2="${(110 + r2 * Math.cos(t)).toFixed(1)}" y2="${(110 - r2 * Math.sin(t)).toFixed(1)}"/>`;
  }
  g.innerHTML = h;
})();

$('bVista').onclick = () => {
  const k = Object.keys(VISTAS); vista = k[(k.indexOf(vista) + 1) % k.length]; $('bVista').textContent = 'Vista: ' + VISTAS[vista];
  if (vista !== 'cajas' && !malla) precargarMalla();
};


$('bSil').onclick = () => { silencioHasta = performance.now() + 30000; msg('Alarma silenciada por 30 segundos. La vigilancia sigue activa.'); };


async function pantallaActiva(on) {
  try {
    if (on) wake = await navigator.wakeLock.request('screen');
    else if (wake) { await wake.release(); wake = null; }
  } catch (e) { /* el navegador puede no permitirlo */ }
}


document.addEventListener('visibilitychange', () => {
  if (!run) return;
  if (document.hidden && !modoVideo) msg('Esta pestaña quedó en segundo plano: el navegador puede frenar el análisis. Mantenla visible.', true);
  else msg(modoVideo ? 'Analizando el video.' : 'Vigilando al conductor.');
});