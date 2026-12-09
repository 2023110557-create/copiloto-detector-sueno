import argparse
import csv
import math
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

try:
    import winsound  # solo Windows
except ImportError:
    winsound = None

BASE = Path(__file__).resolve().parent
FONT = cv2.FONT_HERSHEY_SIMPLEX
COL = {0: (90, 210, 110), 1: (0, 190, 255), 2: (60, 60, 235)}  # BGR
NOMBRE_NIVEL = {0: "NORMAL", 1: "PRECAUCION", 2: "ALERTA"}


# ----------------------------- CONFIGURACIÓN -----------------------------
@dataclass
class Config:
    fuente: object = 0
    modelo: str = None
    conf: float = 0.40
    imgsz: int = 640
    ancho: int = 1280
    alto: int = 720
    tolerancia: float = 0.35        # huecos de detección que se perdonan (seg)
    seg_microsueno: float = 1.0     # ojos cerrados seguidos para marcar microsueño
    seg_critico: float = 2.0        # a este tiempo el riesgo por ojos llega a 100
    seg_distraccion: float = 3.0    # sin ver los ojos para marcar distracción (revisar espejos no cuenta)
    seg_dist_max: float = 12.0      # pasado este tiempo ya no es distracción: pasa a 'NO SE VE AL CONDUCTOR' (sin alarma continua)
    seg_alarma_max: float = 8.0     # la alarma suena como máximo esto por cada episodio
    seg_bostezo: float = 2.5        # boca abierta sostenida = bostezo
    ventana_perclos: float = 30.0   # seg de la ventana móvil
    umbral_perclos: float = 0.25    # 25% del tiempo con ojos cerrados = fatiga
    ventana_bostezos: float = 600.0
    bostezos_fatiga: int = 3
    guardar_video: bool = True
    sonido: bool = True


# ----------------------------- LÓGICA TEMPORAL -----------------------------
class Cronometro:
    """Mide cuánto tiempo seguido se cumple una condición, perdonando huecos cortos."""

    def __init__(self, tolerancia):
        self.tol, self.inicio, self.ultimo = tolerancia, None, 0.0

    def actualizar(self, activo, ahora):
        """Devuelve la duración del episodio cuando termina; si no, None."""
        if activo:
            if self.inicio is None:
                self.inicio = ahora
            self.ultimo = ahora
        elif self.inicio is not None and ahora - self.ultimo > self.tol:
            duracion = self.ultimo - self.inicio
            self.inicio = None
            return duracion
        return None

    def duracion(self, ahora):
        return 0.0 if self.inicio is None else ahora - self.inicio


class Ventana:
    """Fracción de tiempo 'cerrado' dentro de una ventana móvil (PERCLOS)."""

    def __init__(self, segundos):
        self.seg, self.datos, self.cerrado, self.total = segundos, deque(), 0.0, 0.0

    def agregar(self, t, dt, cerrado):
        self.datos.append((t, dt, cerrado))
        self.total += dt
        self.cerrado += dt if cerrado else 0.0
        while self.datos and t - self.datos[0][0] > self.seg:
            _, d0, c0 = self.datos.popleft()
            self.total -= d0
            self.cerrado -= d0 if c0 else 0.0

    @property
    def fraccion(self):
        return self.cerrado / self.total if self.total > 3.0 else 0.0


@dataclass
class Analisis:
    nivel: int = 0
    riesgo: float = 0.0
    motivos: list = field(default_factory=list)
    ojos: str = None
    activo: bool = False
    dur_ojos: float = 0.0
    dur_sin: float = 0.0
    dur_boca: float = 0.0
    perclos: float = 0.0
    parpadeos_min: int = 0
    bostezos: int = 0
    total_micro: int = 0
    total_dist: int = 0
    eventos: list = field(default_factory=list)
    historial: list = field(default_factory=list)


class Monitor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.t_ojos = Cronometro(cfg.tolerancia)
        self.t_sin = Cronometro(cfg.tolerancia)
        self.t_boca = Cronometro(cfg.tolerancia)
        self.perclos = Ventana(cfg.ventana_perclos)
        self.parpadeos, self.bostezos = deque(), deque()
        self.hist = deque(maxlen=240)
        self.riesgo = 0.0
        self.activo = False  # se activa al ver ojos por primera vez
        self.micro = self.dist = self.bost = False
        self.total_micro = self.total_dist = 0

    def actualizar(self, ojos, boca_abierta, ahora, dt):
        c, ev = self.cfg, []
        if ojos is not None:
            self.activo = True

        # Ojos cerrados / microsueño / parpadeos
        fin = self.t_ojos.actualizar(ojos == "cerrados", ahora)
        if fin is not None:
            if 0.04 <= fin < 0.7:
                self.parpadeos.append(ahora)
            if self.micro:
                ev.append(("FIN_MICROSUENO", "", fin))
            self.micro = False
        dur_ojos = self.t_ojos.duracion(ahora)
        if dur_ojos >= c.seg_microsueno and not self.micro:
            self.micro = True
            self.total_micro += 1
            ev.append(("MICROSUENO", "ojos cerrados", dur_ojos))

        # Distracción (no se ven los ojos)
        fin = self.t_sin.actualizar(self.activo and ojos is None, ahora)
        if fin is not None:
            if self.dist:
                ev.append(("FIN_DISTRACCION", "", fin))
            self.dist = False
        dur_sin = self.t_sin.duracion(ahora)
        if dur_sin >= c.seg_distraccion and not self.dist:
            self.dist = True
            self.total_dist += 1
            ev.append(("DISTRACCION", "no se ven los ojos", dur_sin))

        # Bostezos (boca abierta sostenida)
        fin = self.t_boca.actualizar(boca_abierta, ahora)
        if fin is not None:
            self.bost = False
        dur_boca = self.t_boca.duracion(ahora)
        if dur_boca >= c.seg_bostezo and not self.bost:
            self.bost = True
            self.bostezos.append(ahora)
            ev.append(("BOSTEZO", "boca abierta sostenida", dur_boca))

        while self.bostezos and ahora - self.bostezos[0] > c.ventana_bostezos:
            self.bostezos.popleft()
        while self.parpadeos and ahora - self.parpadeos[0] > 60:
            self.parpadeos.popleft()

        # PERCLOS
        if ojos is not None:
            self.perclos.agregar(ahora, dt, ojos == "cerrados")
        perclos = self.perclos.fraccion

        # Motivos activos
        perdido = self.dist and dur_sin >= c.seg_dist_max  # se fue, lentes oscuros, cámara tapada...
        motivos = []
        if self.micro:
            motivos.append("MICROSUENO")
        if self.dist and not perdido:
            motivos.append("DISTRACCION")
        elif perdido:
            motivos.append("NO SE VE AL CONDUCTOR")
        if perclos >= c.umbral_perclos:
            motivos.append("FATIGA (PERCLOS)")
        if len(self.bostezos) >= c.bostezos_fatiga:
            motivos.append("FATIGA (BOSTEZOS)")

        # Riesgo 0-100 (sube rápido, baja lento)
        c_ojos = min(1, dur_ojos / c.seg_critico) * 100
        c_dist = 40 if perdido else min(1, dur_sin / (c.seg_distraccion * 2)) * 85
        c_perc = min(1, perclos / (c.umbral_perclos * 1.6)) * 70
        c_yawn = min(1, len(self.bostezos) / c.bostezos_fatiga) * 45
        objetivo = min(100.0, max(c_ojos, c_dist) + 0.5 * c_perc + 0.3 * c_yawn)
        tau = 0.25 if objetivo > self.riesgo else 4.0
        self.riesgo += (objetivo - self.riesgo) * (1 - math.exp(-dt / tau))
        self.hist.append(self.riesgo)

        if self.micro or (not perdido and (self.dist or self.riesgo >= 70)):
            nivel = 2
        elif motivos or self.riesgo >= 35:
            nivel = 1
        else:
            nivel = 0

        return Analisis(
            nivel, self.riesgo, motivos, ojos, self.activo, dur_ojos, dur_sin, dur_boca,
            perclos, len(self.parpadeos), len(self.bostezos), self.total_micro,
            self.total_dist, ev, list(self.hist),
        )


# ----------------------------- INTERPRETACIÓN DEL MODELO -----------------------------
def estado_ojo(det, lado):
    cerrado = det.get(f"eye{lado}close", 0.0)
    abierto = det.get(f"eye{lado}open", 0.0)
    if cerrado == 0 and abierto == 0:
        return None
    return "cerrado" if cerrado > abierto else "abierto"


def interpretar(resultado, nombres):
    """Convierte las detecciones del frame en: estado de ojos y si la boca está abierta."""
    det = {}
    for caja in resultado.boxes:
        n = nombres[int(caja.cls[0])].lower()
        det[n] = max(det.get(n, 0.0), float(caja.conf[0]))
    vistos = [e for e in (estado_ojo(det, "left"), estado_ojo(det, "right")) if e]
    if not vistos:
        ojos = None
    else:
        ojos = "cerrados" if all(e == "cerrado" for e in vistos) else "abiertos"
    boca_abierta = det.get("mouthopen", 0.0) > det.get("mouthclose", 0.0)
    return ojos, boca_abierta


# ----------------------------- ENTRADA / SALIDA -----------------------------
class Camara:
    """Webcam en un hilo aparte (siempre el frame más reciente); video = frame por frame."""

    def __init__(self, fuente, ancho, alto):
        self.es_camara = isinstance(fuente, int)
        api = cv2.CAP_DSHOW if (self.es_camara and sys.platform == "win32") else cv2.CAP_ANY
        self.cap = cv2.VideoCapture(fuente, api)
        if not self.cap.isOpened():
            raise RuntimeError(f"No pude abrir la fuente de video: {fuente}")
        if self.es_camara:
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, ancho)
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, alto)
        self.fps_video = self.cap.get(cv2.CAP_PROP_FPS) or 30
        self.n = 0
        self.ok, self.frame = True, None
        self.nuevo, self.activo = threading.Event(), True
        if self.es_camara:
            threading.Thread(target=self._bucle, daemon=True).start()

    def _bucle(self):
        while self.activo:
            ok, f = self.cap.read()
            if not ok:
                self.ok = False
                self.nuevo.set()
                break
            self.frame = f
            self.nuevo.set()

    def leer(self):
        """Devuelve (ok, frame, tiempo). En video el tiempo sigue al video, no al reloj."""
        if not self.es_camara:
            ok, f = self.cap.read()
            self.n += 1
            return ok, f, self.n / self.fps_video
        if not self.nuevo.wait(1.0):
            return False, None, time.time()
        self.nuevo.clear()
        return self.ok and self.frame is not None, self.frame, time.time()

    def cerrar(self):
        self.activo = False
        time.sleep(0.05)
        self.cap.release()


class Registro:
    def __init__(self):
        ruta = BASE / "registro_eventos.csv"
        nuevo = not ruta.exists()
        self.f = open(ruta, "a", newline="", encoding="utf-8")
        self.w = csv.writer(self.f)
        if nuevo:
            self.w.writerow(["fecha_hora", "evento", "detalle", "duracion_s"])

    def escribir(self, tipo, detalle, dur):
        self.w.writerow([datetime.now().isoformat(timespec="seconds"), tipo, detalle, f"{dur:.2f}"])
        self.f.flush()


class Sonido:
    def __init__(self, activo):
        self.activo = activo and winsound is not None

    def pitar(self, hz, ms):  # en un hilo para no congelar el video
        if self.activo:
            threading.Thread(target=winsound.Beep, args=(hz, ms), daemon=True).start()


def buscar_modelo(ruta):
    if ruta:
        return Path(ruta)
    preferido = BASE / "entrenamiento_gpu" / "weights" / "best.pt"
    if preferido.exists():
        return preferido
    candidatos = list(BASE.glob("**/weights/best.pt")) + list(BASE.glob("best.pt"))
    if not candidatos:
        raise FileNotFoundError("No encontré ningún best.pt. Usa --modelo ruta/best.pt")
    return max(candidatos, key=lambda p: p.stat().st_mtime)


# ----------------------------- DIBUJO -----------------------------
def txt(img, s_, x, y, esc, col=(235, 235, 235), g=1):
    cv2.putText(img, s_, (int(x), int(y)), FONT, esc, (0, 0, 0), g + 2, cv2.LINE_AA)
    cv2.putText(img, s_, (int(x), int(y)), FONT, esc, col, g, cv2.LINE_AA)


def oscurecer(img, x, y, w, h, alfa=0.65):
    sub = img[y:y + h, x:x + w]
    cv2.addWeighted(sub, 1 - alfa, np.zeros_like(sub), alfa, 0, sub)


def dibujar_cajas(img, resultado, nombres):
    for caja in resultado.boxes:
        x1, y1, x2, y2 = map(int, caja.xyxy[0].tolist())
        n = nombres[int(caja.cls[0])]
        k = n.lower()
        if k.startswith("eye"):
            col = COL[2] if k.endswith("close") else COL[0]
        else:
            col = COL[1] if k == "mouthopen" else (190, 190, 190)
        cv2.rectangle(img, (x1, y1), (x2, y2), col, 2)
        txt(img, f"{n} {float(caja.conf[0]):.2f}", x1, max(14, y1 - 6), 0.45, col)


def dibujar_hud(img, a, fps, t, conf, panel=True):
    h, w = img.shape[:2]
    s = max(0.55, w / 1280)
    col = COL[a.nivel]
    esc, lin = 0.6 * s, 26 * s

    if a.nivel == 2:
        cv2.rectangle(img, (0, 0), (w - 1, h - 1), col, int(8 * s))
        if int(t * 4) % 2 == 0:
            cv2.rectangle(img, (0, h - int(64 * s)), (w, h), col, -1)
        else:
            oscurecer(img, 0, h - int(64 * s), w, int(64 * s), 0.7)
        txt(img, "ALERTA: " + (a.motivos[0] if a.motivos else "RIESGO ALTO"),
            20 * s, h - 22 * s, 1.1 * s, (255, 255, 255), 3)
    elif a.nivel == 1 and a.motivos:
        oscurecer(img, 0, h - int(44 * s), w, int(44 * s), 0.7)
        txt(img, "PRECAUCION: " + a.motivos[0], 20 * s, h - 14 * s, 0.85 * s, col, 2)
    else:
        txt(img, "q salir | r reiniciar | s captura | h panel | +/- confianza | p pausa | m silenciar",
            14 * s, h - 12 * s, 0.45 * s, (200, 200, 200))

    if not panel:
        return
    x0, y0, pw, ph = 14, 14, int(340 * s), int(236 * s)
    oscurecer(img, x0, y0, pw, ph)
    y = y0 + lin
    txt(img, f"ESTADO: {NOMBRE_NIVEL[a.nivel]}", x0 + 12, y, 0.8 * s, col, 2)
    y += lin * 0.9
    bw = pw - 24
    cv2.rectangle(img, (x0 + 12, int(y)), (x0 + 12 + bw, int(y + 16 * s)), (90, 90, 90), 1)
    cv2.rectangle(img, (x0 + 13, int(y) + 1),
                  (x0 + 12 + int(bw * a.riesgo / 100), int(y + 16 * s) - 1), col, -1)
    y += lin * 1.2
    txt(img, f"Riesgo: {a.riesgo:.0f}/100", x0 + 12, y, esc)
    y += lin
    if not a.activo:
        ojos = "ESPERANDO ROSTRO..."
    elif a.ojos is None:
        ojos = f"NO SE VEN ({a.dur_sin:.1f}s)"
    elif a.ojos == "cerrados":
        ojos = f"CERRADOS ({a.dur_ojos:.1f}s)"
    else:
        ojos = "ABIERTOS"
    txt(img, f"Ojos: {ojos}", x0 + 12, y, esc)
    y += lin
    txt(img, f"PERCLOS: {a.perclos * 100:.0f}%   Parpadeos/min: {a.parpadeos_min}", x0 + 12, y, esc)
    y += lin
    txt(img, f"Bostezos (10 min): {a.bostezos}", x0 + 12, y, esc)
    y += lin
    txt(img, f"Microsuenos: {a.total_micro}   Distracciones: {a.total_dist}", x0 + 12, y, esc)
    txt(img, f"{fps:.0f} FPS  conf {conf:.2f}", x0 + 12, y0 + ph - 8 * s, 0.45 * s, (200, 200, 200))

    # Gráfico de riesgo (arriba a la derecha)
    if len(a.historial) > 2:
        cw, ch = int(300 * s), int(80 * s)
        gx, gy = w - cw - 14, 14
        oscurecer(img, gx, gy, cw, ch)
        for umbral in (35, 70):
            yy = gy + ch - 2 - int((ch - 4) * umbral / 100)
            cv2.line(img, (gx, yy), (gx + cw, yy), (110, 110, 110), 1)
        xs = np.linspace(gx, gx + cw - 1, len(a.historial))
        ys = gy + ch - 2 - np.array(a.historial) / 100 * (ch - 4)
        pts = np.stack([xs, ys], 1).astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(img, [pts], False, col, 2, cv2.LINE_AA)
        txt(img, "Riesgo en el tiempo", gx + 8, gy + 16 * s, 0.45 * s, (200, 200, 200))


# ----------------------------- PROGRAMA PRINCIPAL -----------------------------
def parsear():
    p = argparse.ArgumentParser(description="Detector avanzado de microsueño y distracción")
    p.add_argument("--fuente", default="0", help="0 = webcam, o ruta de un video")
    p.add_argument("--modelo", default=None, help="ruta al best.pt")
    p.add_argument("--conf", type=float, default=None)
    p.add_argument("--imgsz", type=int, default=None)
    p.add_argument("--sin-video", action="store_true", help="no grabar el video")
    p.add_argument("--sin-sonido", action="store_true")
    a = p.parse_args()
    cfg = Config()
    cfg.fuente = int(a.fuente) if a.fuente.isdigit() else a.fuente
    cfg.modelo = a.modelo
    cfg.conf = a.conf if a.conf is not None else cfg.conf
    cfg.imgsz = a.imgsz if a.imgsz is not None else cfg.imgsz
    cfg.guardar_video = not a.sin_video
    cfg.sonido = not a.sin_sonido
    return cfg


def main():
    cfg = parsear()
    import torch
    gpu = torch.cuda.is_available()
    ruta = buscar_modelo(cfg.modelo)
    modelo = YOLO(str(ruta))
    nombres = modelo.names
    print("Modelo:", ruta)
    print("Dispositivo:", torch.cuda.get_device_name(0) if gpu else "CPU (será más lento)")
    print("Clases:", ", ".join(nombres.values()))
    opciones = dict(imgsz=cfg.imgsz, device=0 if gpu else "cpu", half=gpu, verbose=False)
    modelo.predict(np.zeros((cfg.imgsz, cfg.imgsz, 3), np.uint8), **opciones)  # calentamiento

    cam = Camara(cfg.fuente, cfg.ancho, cfg.alto)
    monitor, registro, sonido = Monitor(cfg), Registro(), Sonido(cfg.sonido)
    (BASE / "evidencias").mkdir(exist_ok=True)
    (BASE / "grabaciones").mkdir(exist_ok=True)

    salida, ruta_video = None, None
    n, t0_fps, fps, t_prev, ultimo_pitido, ultima_foto, nivel_prev = 0, time.time(), 0.0, None, 0, -99, 0
    inicio_alarma = motivo_alarma = None
    silencio_hasta, ahora = 0.0, 0.0
    mostrar_panel, pausa, conf = True, False, cfg.conf
    a, anotado = Analisis(), None

    def guardar_foto(prefijo):
        if anotado is not None:
            f = BASE / "evidencias" / f"{prefijo}_{datetime.now():%Y%m%d_%H%M%S}.jpg"
            cv2.imwrite(str(f), anotado)
            print("Captura guardada:", f.name)

    print("Corriendo. Presiona 'q' con la ventana del video seleccionada para salir.")
    while True:
        if not pausa:
            ok, frame, ahora = cam.leer()
            if not ok:
                break
            dt = 0.033 if t_prev is None else min(max(ahora - t_prev, 0.001), 0.25)
            t_prev = ahora
            fps = 0.9 * fps + 0.1 / dt if fps else 1 / dt

            resultado = modelo.predict(frame, conf=conf, **opciones)[0]
            ojos, boca = interpretar(resultado, nombres)
            a = monitor.actualizar(ojos, boca, ahora, dt)

            anotado = frame.copy()
            dibujar_cajas(anotado, resultado, nombres)
            dibujar_hud(anotado, a, fps, ahora, conf, mostrar_panel)

            for tipo, detalle, dur in a.eventos:
                registro.escribir(tipo, detalle, dur)
                print(f"[{tipo}] {detalle} {dur:.1f}s")
                if tipo in ("MICROSUENO", "DISTRACCION") and ahora - ultima_foto > 5:
                    guardar_foto(tipo.lower())
                    ultima_foto = ahora
            # La alarma suena un máximo por episodio y se vuelve a armar cuando cambia el motivo o se normaliza
            motivo = a.motivos[0] if a.motivos else None
            if a.nivel < 2:
                inicio_alarma = motivo_alarma = None
            elif motivo != motivo_alarma or inicio_alarma is None:
                inicio_alarma, motivo_alarma = ahora, motivo
            if (a.nivel == 2 and ahora > silencio_hasta and ahora - ultimo_pitido > 0.8
                    and ahora - inicio_alarma < cfg.seg_alarma_max):
                sonido.pitar(1800, 300)
                ultimo_pitido = ahora
            elif a.nivel == 1 and nivel_prev == 0 and ahora > silencio_hasta:
                sonido.pitar(1000, 150)
            nivel_prev = a.nivel

            # La grabación se abre tras medir la velocidad real de procesamiento
            n += 1
            if cfg.guardar_video and salida is None and n == 30:
                fps_real = cam.fps_video if not cam.es_camara else 30 / (time.time() - t0_fps)
                fps_real = min(max(fps_real, 5), 60)
                ruta_video = BASE / "grabaciones" / f"sesion_{datetime.now():%Y%m%d_%H%M%S}.mp4"
                al, an = anotado.shape[:2]
                salida = cv2.VideoWriter(str(ruta_video), cv2.VideoWriter_fourcc(*"mp4v"), fps_real, (an, al))
            if salida is not None:
                salida.write(anotado)

        if anotado is not None:
            cv2.imshow("Detector de microsueno y distraccion", anotado)
        tecla = cv2.waitKey(1) & 0xFF
        if tecla in (ord("q"), 27):
            break
        elif tecla == ord("r"):
            monitor = Monitor(cfg)
            print("Estadísticas reiniciadas")
        elif tecla == ord("s"):
            guardar_foto("captura")
        elif tecla == ord("h"):
            mostrar_panel = not mostrar_panel
        elif tecla == ord("p"):
            pausa = not pausa
        elif tecla == ord("m"):
            silencio_hasta = ahora + 30
            print("Alarma silenciada 30 s")
        elif tecla in (ord("+"), ord("=")):
            conf = min(0.9, conf + 0.05)
        elif tecla in (ord("-"), ord("_")):
            conf = max(0.1, conf - 0.05)

    cam.cerrar()
    if salida is not None:
        salida.release()
        print("Video guardado en:", ruta_video)
    registro.f.close()
    cv2.destroyAllWindows()
    print(f"Resumen: {a.total_micro} microsueños, {a.total_dist} distracciones. "
          f"Eventos en registro_eventos.csv")


if __name__ == "__main__":
    main()