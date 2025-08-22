from flask import Flask, request, jsonify
from flask_cors import CORS
import os
import re
import requests
from xml.etree import ElementTree as ET

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}, r"/health": {"origins": "*"}})

# --- Rutas de control ---
@app.get("/")
def home():
    return jsonify({"service": "spainroom-cedula", "ok": True}), 200

@app.get("/health")
def health():
    return {"ok": True}, 200

# --- Configuración Catastro ---
CATASTRO_BASE = "https://ovc.catastro.meh.es/OVCServWeb/OVCWcfCallejero/COVCCallejero.svc"
HTTP_TIMEOUT = 15
HEADERS = {"User-Agent": "SpainRoom/1.0 (+verificacion)"}

SP_CERT = os.environ.get("SP_CERT")
SP_KEY  = os.environ.get("SP_KEY")
SP_CA   = os.environ.get("SP_CA")
USE_MTLS = bool(SP_CERT and SP_KEY and SP_CA)

RC_RE = re.compile(r"^[A-Z0-9]{14,20}$", re.I)

def _get(url: str, params: dict, mtls: bool = False) -> str:
    kwargs = dict(headers=HEADERS, timeout=HTTP_TIMEOUT)
    if mtls and USE_MTLS:
        kwargs["cert"] = (SP_CERT, SP_KEY)
        kwargs["verify"] = SP_CA
    r = requests.get(url, params=params, **kwargs)
    r.raise_for_status()
    return r.text

def consulta_dnprc(rc: str) -> str:
    url = f"{CATASTRO_BASE}/Consulta_DNPRC"
    return _get(url, {"RC": rc}, mtls=False)

def consulta_dnploc(prov: str, muni: str, tipo_via: str, nombre_via: str, numero, **kwargs) -> str:
    url = f"{CATASTRO_BASE}/Consulta_DNPLOC"
    params = {
        "Provincia": prov or "",
        "Municipio": muni or "",
        "TipoVia": tipo_via or "",
        "NombreVia": nombre_via or "",
        "Numero": str(numero or "").strip(),
        "Bloque": kwargs.get("bloque", "") or "",
        "Escalera": kwargs.get("escalera", "") or "",
        "Planta": kwargs.get("planta", "") or "",
        "Puerta": kwargs.get("puerta", "") or "",
        "SRS": "EPSG:4326",
    }
    return _get(url, params, mtls=False)

def parse_catastro_any(xml_text: str):
    """Extrae RC y dirección del XML de Catastro."""
    try:
        root = ET.fromstring(xml_text)
        rc = None
        direccion = None
        for elem in root.iter():
            tag = elem.tag.lower()
            txt = (elem.text or "").strip()
            if not txt:
                continue
            if tag.endswith("rc") and not rc:
                rc = txt.upper()
            if ("ldt" in tag or "np" in tag or "dir" in tag) and not direccion:
                direccion = txt
            if rc and direccion:
                break
        return rc, direccion
    except Exception:
        return None, None

# --- Endpoint de verificación ---
@app.post("/api/cedula/verificar")
def verificar():
    data = request.get_json(silent=True) or {}
    rc_in = (data.get("rc") or "").replace(" ", "").upper()

    # 1) RC directa
    if rc_in:
        if not RC_RE.match(rc_in):
            return jsonify({
                "ok": False, "cedula_status": "PENDING",
                "reason": "RC con formato inválido (14–20 alfanuméricos)."
            }), 400
        try:
            xml = consulta_dnprc(rc_in)
            rc_cat, dir_cat = parse_catastro_any(xml)
            if not rc_cat:
                return jsonify({
                    "ok": False, "cedula_status": "PENDING",
                    "reason": "Catastro no devuelve inmueble para esa RC."
                }), 404
            return jsonify({
                "ok": True, "rc": rc_cat, "address_ok": bool(dir_cat),
                "cedula_status": "PENDING",
                "reason": "Catastro verificado. Falta comprobación de cédula (sede o documento)."
            }), 200
        except requests.HTTPError as e:
            code = getattr(e.response, "status_code", 502)
            return jsonify({"ok": False, "cedula_status": "PENDING",
                            "reason": f"Error Catastro RC: {code}"}), 502
        except Exception as e:
            return jsonify({"ok": False, "cedula_status": "PENDING",
                            "reason": f"Error interno RC: {str(e)[:160]}"}), 500

    # 2) Dirección → RC
    prov = (data.get("provincia") or "").strip()
    muni = (data.get("municipio") or "").strip()
    tipo_via = (data.get("tipo_via") or "").strip()
    nombre_via = (data.get("nombre_via") or "").strip()
    numero = data.get("numero")

    if not (prov and muni and nombre_via and numero):
        return jsonify({
            "ok": False, "cedula_status": "PENDING",
            "reason": "Dirección incompleta: provincia, municipio, vía y número son obligatorios."
        }), 400

    try:
        xml = consulta_dnploc(
            prov, muni, tipo_via, nombre_via, numero,
            bloque=data.get("bloque"), escalera=data.get("escalera"),
            planta=data.get("planta"), puerta=data.get("puerta")
        )
        rc_cat, dir_cat = parse_catastro_any(xml)
        if not rc_cat:
            return jsonify({
                "ok": False, "cedula_status": "PENDING",
                "reason": "Catastro no devuelve RC para esa dirección."
            }), 404
        return jsonify({
            "ok": True, "rc": rc_cat, "address_ok": bool(dir_cat),
            "cedula_status": "PENDING",
            "reason": "Catastro resuelto. Falta comprobación de cédula (sede o documento)."
        }), 200
    except requests.HTTPError as e:
        code = getattr(e.response, "status_code", 502)
        return jsonify({"ok": False, "cedula_status": "PENDING",
                        "reason": f"Error Catastro LOC: {code}"}), 502
    except Exception as e:
        return jsonify({"ok": False, "cedula_status": "PENDING",
                        "reason": f"Error interno LOC: {str(e)[:160]}"}), 500

# --- Punto de entrada ---
if __name__ == "__main__":
    port = int(os.getenv("PORT", 5001))
    app.run(host="0.0.0.0", port=port)
