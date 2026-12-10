import os
from dotenv import load_dotenv
import asyncio
import json
import os
import platform
import shutil
import uuid
from datetime import datetime
from typing import Dict, Optional
import gspread
from google.oauth2.service_account import Credentials
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

# --- CONFIGURACIÓN GOOGLE SHEETS Y ARCHIVOS LOCALES ---
load_dotenv()
SHEET_ID = os.getenv("SHEET_ID")
SHEET_TAB = "Equipos IP Activos"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

CHECKLIST_FILE = "checklist_tests.json"
DOCS_META_FILE = "documentacion_db.json"
UPLOADS_DIR = "uploads_docs"

os.makedirs(UPLOADS_DIR, exist_ok=True)

creds = Credentials.from_service_account_file("credentials.json", scopes=SCOPES)
gc = gspread.authorize(creds)

app = FastAPI(title="Migración IP Denwa → Issabel")
templates = Jinja2Templates(directory="templates")
app.mount("/uploads_docs", StaticFiles(directory=UPLOADS_DIR), name="uploads_docs")


class UpdateEquipo(BaseModel):
    sip_extension: int
    ip: Optional[str] = None
    mac: Optional[str] = None
    marca: Optional[str] = None
    modelo: Optional[str] = None
    edificio: Optional[str] = None
    piso: Optional[str] = None
    area: Optional[str] = None
    tipo: Optional[str] = None
    descripcion: Optional[str] = None
    estado: Optional[str] = None
    observaciones: Optional[str] = None
    tecnico: Optional[str] = "Equipo IT"


class ChecklistSavePayload(BaseModel):
    piloto_sip: str
    tecnico: Optional[str] = "Equipo IT"
    modelos: Dict[str, dict]


class DocNotaPayload(BaseModel):
    id: Optional[str] = None
    titulo: str
    categoria: Optional[str] = "Procedimiento"
    contenido_html: str
    tecnico: Optional[str] = "Equipo IT"


def get_worksheet():
    sh = gc.open_by_key(SHEET_ID)
    return sh.worksheet(SHEET_TAB)


def read_json_file(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_file(path: str, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/equipos")
def listar_equipos():
    ws = get_worksheet()
    records = ws.get_all_records()
    data = []
    internos_migrados = []

    for idx, r in enumerate(records, start=2):
        estado_real = str(r.get("Estado", "")).strip()
        estado_final = estado_real if estado_real else "Pendiente Denwa"
        sip_str = str(r.get("SIP Extension", "")).strip()

        if estado_final == "Migrado Issabel" and sip_str:
            internos_migrados.append(sip_str)

        data.append({
            "row": idx,
            "sip": sip_str,
            "ip": str(r.get("IP", "")).strip(),
            "mac": str(r.get("MAC Address", "")).strip(),
            "marca": str(r.get("Marca", "")).strip(),
            "modelo": str(r.get("Modelo", "")).strip(),
            "edificio": str(r.get("Edificio", "")).strip(),
            "piso": str(r.get("Piso", "")).strip(),
            "area": str(r.get("Area", "")).strip(),
            "tipo": str(r.get("Tipo", "")).strip(),
            "descripcion": str(r.get("Descripcion", "")).strip(),
            "observaciones": str(r.get("Observaciones", "")).strip(),
            "estado": estado_final,
        })

    # Si hay internos en estado "Migrado Issabel", traer sus IPs desde AMI
    if internos_migrados:
        ips_ami = obtener_ips_sip_ami(internos_migrados)
        for item in data:
            if item["estado"] == "Migrado Issabel" and item["sip"] in ips_ami:
                item["ip"] = ips_ami[item["sip"]]

    return {"total": len(data), "equipos": data}


@app.post("/api/equipos/actualizar")
def actualizar_equipo(payload: UpdateEquipo):
    ws = get_worksheet()
    headers = ws.row_values(1)

    cell = ws.find(str(payload.sip_extension), in_column=1)
    if not cell:
        raise HTTPException(status_code=404, detail="Interno no encontrado")

    field_map = {
        "IP": payload.ip,
        "MAC Address": payload.mac,
        "Marca": payload.marca,
        "Modelo": payload.modelo,
        "Edificio": payload.edificio,
        "Piso": payload.piso,
        "Area": payload.area,
        "Tipo": payload.tipo,
        "Descripcion": payload.descripcion,
        "Estado": payload.estado,
    }

    row_vals = ws.row_values(cell.row)
    while len(row_vals) < len(headers):
        row_vals.append("")

    changed = False
    for col_name, new_val in field_map.items():
        if new_val is not None and col_name in headers:
            col_idx = headers.index(col_name)
            row_vals[col_idx] = str(new_val).strip()
            changed = True

    if payload.observaciones is not None and "Observaciones" in headers:
        col_obs_idx = headers.index("Observaciones")
        obs_clean = str(payload.observaciones).strip()
        if obs_clean and not obs_clean.startswith("["):
            stamp = datetime.now().strftime("%d/%m %H:%M")
            obs_clean = f"[{stamp} - {payload.tecnico}] {obs_clean}"
        row_vals[col_obs_idx] = obs_clean
        changed = True

    if changed:
        ws.update(f"A{cell.row}", [row_vals])

    return {"ok": True, "sip": payload.sip_extension, "row": cell.row}


@app.get("/api/checklist")
def obtener_checklist():
    return {"checklist": read_json_file(CHECKLIST_FILE, {})}


@app.post("/api/checklist")
def guardar_checklist(payload: ChecklistSavePayload):
    db = read_json_file(CHECKLIST_FILE, {})
    db[str(payload.piloto_sip)] = {
        "piloto_sip": str(payload.piloto_sip),
        "tecnico": payload.tecnico or "Equipo IT",
        "updated_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "modelos": payload.modelos,
    }
    write_json_file(CHECKLIST_FILE, db)
    return {"ok": True, "piloto_sip": payload.piloto_sip, "checklist": db}


# --- ENDPOINTS DE DOCUMENTACIÓN ---
@app.get("/api/docs")
def listar_documentacion():
    return read_json_file(DOCS_META_FILE, {"archivos": [], "notas": []})


@app.post("/api/docs/upload")
async def subir_archivo_doc(
    file: UploadFile = File(...),
    categoria: str = Form("General"),
    tecnico: str = Form("Equipo IT")
):
    db = read_json_file(DOCS_META_FILE, {"archivos": [], "notas": []})
    ext = os.path.splitext(file.filename)[1].lower()
    safe_id = uuid.uuid4().hex[:10]
    stored_name = f"{safe_id}_{file.filename}"
    dest_path = os.path.join(UPLOADS_DIR, stored_name)

    with open(dest_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    size_kb = round(os.path.getsize(dest_path) / 1024, 1)
    item = {
        "id": safe_id,
        "nombre": file.filename,
        "stored_name": stored_name,
        "url": f"/uploads_docs/{stored_name}",
        "ext": ext.replace(".", "").upper() or "FILE",
        "size_kb": size_kb,
        "categoria": categoria,
        "tecnico": tecnico,
        "fecha": datetime.now().strftime("%d/%m/%Y %H:%M")
    }
    db["archivos"].insert(0, item)
    write_json_file(DOCS_META_FILE, db)
    return {"ok": True, "archivo": item, "db": db}


@app.post("/api/docs/upload-inline-image")
async def subir_imagen_editor(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename)[1].lower() or ".png"
    stored_name = f"img_{uuid.uuid4().hex[:10]}{ext}"
    dest_path = os.path.join(UPLOADS_DIR, stored_name)
    with open(dest_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    return {"ok": True, "url": f"/uploads_docs/{stored_name}"}


@app.delete("/api/docs/archivo/{file_id}")
def eliminar_archivo_doc(file_id: str):
    db = read_json_file(DOCS_META_FILE, {"archivos": [], "notas": []})
    target = next((a for a in db["archivos"] if a["id"] == file_id), None)
    if target:
        path = os.path.join(UPLOADS_DIR, target["stored_name"])
        if os.path.exists(path):
            os.remove(path)
        db["archivos"] = [a for a in db["archivos"] if a["id"] != file_id]
        write_json_file(DOCS_META_FILE, db)
    return {"ok": True, "db": db}


@app.post("/api/docs/nota")
def guardar_nota_doc(payload: DocNotaPayload):
    db = read_json_file(DOCS_META_FILE, {"archivos": [], "notas": []})
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
    if payload.id:
        for n in db["notas"]:
            if n["id"] == payload.id:
                n["titulo"] = payload.titulo
                n["categoria"] = payload.categoria or "Procedimiento"
                n["contenido_html"] = payload.contenido_html
                n["tecnico"] = payload.tecnico or "Equipo IT"
                n["fecha"] = now_str
                break
    else:
        db["notas"].insert(0, {
            "id": uuid.uuid4().hex[:10],
            "titulo": payload.titulo,
            "categoria": payload.categoria or "Procedimiento",
            "contenido_html": payload.contenido_html,
            "tecnico": payload.tecnico or "Equipo IT",
            "fecha": now_str
        })
    write_json_file(DOCS_META_FILE, db)
    return {"ok": True, "db": db}


@app.delete("/api/docs/nota/{nota_id}")
def eliminar_nota_doc(nota_id: str):
    db = read_json_file(DOCS_META_FILE, {"archivos": [], "notas": []})
    db["notas"] = [n for n in db["notas"] if n["id"] != nota_id]
    write_json_file(DOCS_META_FILE, db)
    return {"ok": True, "db": db}


@app.get("/api/test/ping")
async def ping_equipo(ip: str):
    if not ip:
        return {"ip": ip, "online": False, "detail": "Sin IP asignada"}
    param = "-n" if platform.system().lower() == "windows" else "-c"
    timeout_flag = "-w" if platform.system().lower() == "windows" else "-W"
    timeout_val = "1000" if platform.system().lower() == "windows" else "1"

    proc = await asyncio.create_subprocess_exec(
        "ping", param, "1", timeout_flag, timeout_val, ip,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, _ = await proc.communicate()
    online = proc.returncode == 0
    return {"ip": ip, "online": online, "raw": stdout.decode(errors="ignore")[:120]}