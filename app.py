"""Interfaz web del detector. Debe estar en la misma carpeta que detectar.py.
Uso:  py app_web.py   y abre http://127.0.0.1:5000"""
import threading
import time
from dataclasses import asdict

import cv2
import numpy as np
import torch
from flask import Flask, jsonify, render_template, request
from ultralytics import YOLO

from detectar import BASE, Config, Monitor, buscar_modelo, interpretar

app = Flask(__name__)
cfg = Config()
gpu = torch.cuda.is_available()
OPC = dict(imgsz=cfg.imgsz, device=0 if gpu else "cpu", half=gpu, verbose=False)

# Modelos que puedes elegir en la página (carpetas de tus dos entrenamientos)
NOMBRES = {"gpu": "Entrenado con GPU", "cpu": "Entrenado con CPU"}
RUTAS = {
    "gpu": BASE / "entrenamiento_gpu" / "weights" / "best.pt",
    "cpu": BASE / "entrenamiento_cpu" / "weights" / "best.pt",
}
DISPONIBLES = {k: p for k, p in RUTAS.items() if p.exists()}
if not DISPONIBLES:  # si no existen esas carpetas, usa el best.pt que encuentre
    DISPONIBLES = {"unico": buscar_modelo(None)}
    NOMBRES["unico"] = "Modelo del proyecto"

_cache = {}


def cargar(k):
    if k not in _cache:
        m = YOLO(str(DISPONIBLES[k]))
        m.predict(np.zeros((cfg.imgsz, cfg.imgsz, 3), np.uint8), **OPC)  # calentamiento
        _cache[k] = m
    return _cache[k]


actual = "gpu" if "gpu" in DISPONIBLES else next(iter(DISPONIBLES))
modelo = cargar(actual)
print("Modelo:", DISPONIBLES[actual], "| Dispositivo:", torch.cuda.get_device_name(0) if gpu else "CPU")

monitor = Monitor(cfg)
candado = threading.Lock()
t_prev = None


@app.get("/")
def inicio():
    return render_template("panel.html")


@app.get("/modelos")
def modelos():
    return jsonify(actual=actual, modelos=[
        {"id": k, "nombre": n, "disponible": k in DISPONIBLES} for k, n in NOMBRES.items()
    ])


@app.post("/modelo")
def cambiar_modelo():
    global modelo, actual, monitor, t_prev
    k = (request.get_json(silent=True) or {}).get("id")
    if k not in DISPONIBLES:
        return jsonify(error="Ese modelo no está en la carpeta del proyecto."), 400
    with candado:
        modelo, actual = cargar(k), k
        monitor, t_prev = Monitor(cfg), None
    return jsonify(ok=True, nombre=NOMBRES[k])


@app.post("/analizar")
def analizar():
    global t_prev
    archivo = request.files.get("frame")
    if archivo is None:
        return jsonify(error="No llegó ningún frame"), 400
    img = cv2.imdecode(np.frombuffer(archivo.read(), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return jsonify(error="El frame no es una imagen válida"), 400
    h, w = img.shape[:2]
    try:
        conf = min(max(float(request.form.get("conf", cfg.conf)), 0.1), 0.9)
    except ValueError:
        conf = cfg.conf

    with candado:
        res = modelo.predict(img, conf=conf, **OPC)[0]
        ojos, boca = interpretar(res, modelo.names)
        ahora = time.time()
        dt = 0.1 if t_prev is None else min(max(ahora - t_prev, 0.001), 0.25)
        t_prev = ahora
        a = monitor.actualizar(ojos, boca, ahora, dt)
        nombres = modelo.names

    cajas = []
    for c in res.boxes:
        x1, y1, x2, y2 = c.xyxy[0].tolist()
        cajas.append({"n": nombres[int(c.cls[0])], "c": round(float(c.conf[0]), 2),
                      "b": [x1 / w, y1 / h, x2 / w, y2 / h]})
    d = asdict(a)
    d["historial"] = [round(x, 1) for x in d["historial"][-120:]]
    d["cajas"], d["boca"] = cajas, boca
    return jsonify(d)


@app.post("/reiniciar")
def reiniciar():
    global monitor, t_prev
    with candado:
        monitor, t_prev = Monitor(cfg), None
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(debug=False, threaded=True)