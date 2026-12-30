import base64
import os
import queue
import sys
import socket
import threading
import tkinter as tk
from tkinter import scrolledtext
import time
from flask import Flask, jsonify, request
import requests
import urllib3
from PIL import Image
import pystray

# Cola segura para guardar los mensajes de consola desde cualquier hilo
log_queue = queue.Queue()
log_history = []
console_window = None

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
app = Flask(__name__)

API_PORT = 5000
DISCOVERY_PORT = 5005

class LogRedirector:
  """Redirige print() y errores de Flask a la memoria y a la mini ventana."""

  def write(self, message):
    if message:
      log_history.append(message)
      # Limitar historial en memoria para no consumir RAM innecesaria
      if len(log_history) > 1000:
        del log_history[:200]
      log_queue.put(message)

  def flush(self):
    pass


# Redirigir stdout y stderr para capturar todos los logs (incluidos los de Flask)
sys.stdout = LogRedirector()
sys.stderr = LogRedirector()


def obtener_credenciales():
  rutas_posibles = [
      r"C:\Riot Games\League of Legends\lockfile",
      r"D:\Riot Games\League of Legends\lockfile",
      "/Applications/League of Legends.app/Contents/LoL/lockfile",
  ]
  for ruta in rutas_posibles:
    if os.path.exists(ruta):
      with open(ruta, "r") as f:
        partes = f.read().strip().split(":")
      puerto, password, protocolo = partes[2], partes[3], partes[4]
      auth_b64 = base64.b64encode(f"riot:{password}".encode("ascii")).decode(
          "ascii"
      )
      headers = {
          "Authorization": f"Basic {auth_b64}",
          "Accept": "application/json",
          "Content-Type": "application/json",
      }
      return f"{protocolo}://127.0.0.1:{puerto}", headers
  return None, None


def lcu_request(method, endpoint, json_data=None):
  base_url, headers = obtener_credenciales()
  if not base_url:
    return None, 404
  url = f"{base_url}{endpoint}"
  resp = requests.request(
      method, url, headers=headers, json=json_data, verify=False, timeout=3
  )
  try:
    return resp.json(), resp.status_code
  except Exception:
    return {}, resp.status_code

def obtener_broadcast_local():
  """Obtiene la dirección de broadcast de tu red Wi-Fi (ej: 192.168.1.255)."""
  try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("8.8.8.8", 80))
    ip_local = s.getsockname()[0]
    s.close()
    partes = ip_local.split(".")
    return f"{partes[0]}.{partes[1]}.{partes[2]}.255", ip_local
  except Exception:
    return "255.255.255.255", "127.0.0.1"

# --- Hilo de autodescubrimiento UDP para que el celular encuentre el PC solo ---
def anunciar_ip_udp():
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
  sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
  broadcast_ip, ip_local = obtener_broadcast_local()
  mensaje = f"LOL_BRIDGE:{API_PORT}".encode("utf-8")
  print(f"Anunciando servidor ({ip_local}:{API_PORT}) en {broadcast_ip}:{DISCOVERY_PORT}")
  while True:
    try:
      sock.sendto(mensaje, (broadcast_ip, DISCOVERY_PORT))
    except Exception as e:
      print(f"Error UDP: {e}")
    time.sleep(2)


# --- Endpoints para la App Móvil ---


@app.route("/status", methods=["GET"])
def status():
  data, code = lcu_request("GET", "/lol-gameflow/v1/gameflow-phase")
  if code == 200:
    return jsonify({"connected": True, "phase": data})
  return jsonify({"connected": False, "phase": "Offline"})


@app.route("/summoner", methods=["GET"])
def summoner():
  summoner_data, s_code = lcu_request(
      "GET", "/lol-summoner/v1/current-summoner"
  )
  me_data, m_code = lcu_request("GET", "/lol-chat/v1/me")
  if s_code != 200:
    return jsonify({"ok": False}), 404

  return jsonify({
      "ok": True,
      "gameName": summoner_data.get("gameName", ""),
      "tagLine": summoner_data.get("tagLine", ""),
      "profileIconId": summoner_data.get("profileIconId", 29),
      "summonerLevel": summoner_data.get("summonerLevel", 1),
      "availability": (
          me_data.get("availability", "chat") if m_code == 200 else "chat"
      ),
  })


@app.route("/availability", methods=["POST"])
def set_availability():
  nuevo_estado = request.json.get("availability", "chat")
  # Valores válidos en LCU: "chat" (En línea), "away" (Ausente), "offline" (Desconectado), "dnd" (Ocupado)
  _, code = lcu_request(
      "PUT", "/lol-chat/v1/me", {"availability": nuevo_estado}
  )
  return jsonify({"ok": code in (200, 201, 204)})


@app.route("/ready-check/accept", methods=["POST"])
def accept_match():
  _, code = lcu_request("POST", "/lol-matchmaking/v1/ready-check/accept")
  return jsonify({"ok": code in (200, 204)})


@app.route("/ready-check/decline", methods=["POST"])
def decline_match():
  _, code = lcu_request("POST", "/lol-matchmaking/v1/ready-check/decline")
  return jsonify({"ok": code in (200, 204)})


@app.route("/champ-select/session", methods=["GET"])
def champ_select_session():
  data, code = lcu_request("GET", "/lol-champ-select/v1/session")
  if code != 200:
    return jsonify({"ok": False}), code
  return jsonify({"ok": True, "session": data})


@app.route("/champ-select/action/<int:action_id>", methods=["POST"])
def champ_select_action(action_id):
  payload = request.json  # {"championId": 103, "completed": true}
  _, code = lcu_request(
      "PATCH", f"/lol-champ-select/v1/session/actions/{action_id}", payload
  )
  return jsonify({"ok": code in (200, 204)})


@app.route("/champ-select/spells", methods=["POST"])
def update_spells():
  # {"spell1Id": 4, "spell2Id": 14}
  _, code = lcu_request(
      "PATCH", "/lol-champ-select/v1/session/my-selection", request.json
  )
  return jsonify({"ok": code in (200, 204)})


@app.route("/runes", methods=["GET"])
def get_runes():
  pages, code1 = lcu_request("GET", "/lol-perks/v1/pages")
  current, code2 = lcu_request("GET", "/lol-perks/v1/currentpage")
  if code1 != 200:
    return jsonify({"ok": False, "pages": []}), code1
  return jsonify({
      "ok": True,
      "pages": [
          {
              "id": p["id"],
              "name": p["name"],
              "isEditable": p.get("isEditable", False),
              "primaryStyleId": p.get("primaryStyleId", 8000),
              "subStyleId": p.get("subStyleId", 8100),
              "selectedPerkIds": p.get("selectedPerkIds", []),
          }
          for p in pages
      ],
      "currentPageId": current.get("id") if code2 == 200 else None,
  })


@app.route("/runes/select", methods=["POST"])
def select_rune():
  page_id = request.json.get("pageId")
  _, code = lcu_request("PUT", "/lol-perks/v1/currentpage", page_id)
  return jsonify({"ok": code in (200, 204)})

@app.route("/runes/create", methods=["POST"])
def create_rune_page():
  # Espera: {"name": "...", "primaryStyleId": 8000, "subStyleId": 8100, "selectedPerkIds": [...]}
  payload = request.json
  data, code = lcu_request("POST", "/lol-perks/v1/pages", payload)
  return jsonify({"ok": code in (200, 201), "page": data}), code


@app.route("/runes/update/<int:page_id>", methods=["PUT"])
def update_rune_page(page_id):
  payload = request.json
  data, code = lcu_request("PUT", f"/lol-perks/v1/pages/{page_id}", payload)
  return jsonify({"ok": code in (200, 201, 204), "page": data}), code

@app.route("/live-game", methods=["GET"])
def get_live_game():
  """Consulta la Live Client Data API (puerto 2999) cuando estás en partida."""
  try:
    resp = requests.get(
        "https://127.0.0.1:2999/liveclientdata/allgamedata",
        verify=False,
        timeout=1.5,
    )
    if resp.status_code != 200:
      return jsonify({"inGame": False}), 200

    data = resp.json()
    game_time = data.get("gameData", {}).get("gameTime", 0)
    active_player = data.get("activePlayer", {})

    # Posibles identificadores del jugador local
    active_riot_id = (active_player.get("riotId") or "").strip().lower()
    active_game_name = (
        (active_player.get("riotIdGameName") or "").strip().lower()
    )
    active_summoner = (active_player.get("summonerName") or "").strip().lower()

    # Buscar tus estadísticas en la lista allPlayers
    me = None
    for p in data.get("allPlayers", []):
      p_riot_id = (p.get("riotId") or "").strip().lower()
      p_game_name = (p.get("riotIdGameName") or "").strip().lower()
      p_summoner = (p.get("summonerName") or "").strip().lower()

      if (
          (active_riot_id and p_riot_id == active_riot_id)
          or (active_game_name and p_game_name == active_game_name)
          or (active_summoner and p_summoner == active_summoner)
      ):
        me = p
        break

    if not me:
      return jsonify({"inGame": False}), 200

    scores = me.get("scores", {})
    return jsonify({
        "inGame": True,
        "gameTime": game_time,
        "championName": me.get("championName", ""),
        "rawChampionName": me.get("rawChampionName", ""),
        "level": me.get("level", 1),
        "cs": int(scores.get("creepScore", 0)),
        "kills": int(scores.get("kills", 0)),
        "deaths": int(scores.get("deaths", 0)),
        "assists": int(scores.get("assists", 0)),
        "currentGold": int(active_player.get("currentGold", 0)),
    })
  except Exception as e:
    print(f"Error live-game: {e}")
    return jsonify({"inGame": False}), 200

@app.route("/champ-select/skins", methods=["GET"])
def get_skins():
  """Devuelve las skins del campeón fijado, sus chromas desbloqueados y cuál está equipada."""
  skins, code = lcu_request("GET", "/lol-champ-select/v1/skin-carousel-skins")
  if code != 200 or not isinstance(skins, list):
    return jsonify({"ok": False, "skins": []}), code

  resultado = []
  selected_skin_id = None

  for s in skins:
    ownership = s.get("ownership", {})
    owned = ownership.get("owned", False) or s.get("isBase", False)
    if not owned:
      continue

    skin_id = s.get("id")
    is_selected = s.get("selected", False)
    if is_selected:
      selected_skin_id = skin_id

    # Extraer chromas desbloqueados (childSkins)
    chromas = []
    for c in s.get("childSkins", []):
      c_own = c.get("ownership", {})
      if not c_own.get("owned", False):
        continue
      c_id = c.get("id")
      c_selected = c.get("selected", False)
      if c_selected:
        selected_skin_id = c_id
      chromas.append({
          "id": c_id,
          "name": c.get("name", "Chroma"),
          "colors": c.get("colors", []),  # ej: ["#FF0000", "#000000"]
          "selected": c_selected,
      })

    resultado.append({
        "id": skin_id,
        "name": s.get("name", "Clásica"),
        "isBase": s.get("isBase", False),
        "selected": is_selected,
        "splashPath": s.get("splashPath", ""),
        "chromas": chromas,
    })

  return jsonify({
      "ok": True,
      "skins": resultado,
      "selectedSkinId": selected_skin_id,
  })

  return jsonify({
      "ok": True,
      "skins": resultado,
      "selectedSkinId": selected_skin_id,
  })


@app.route("/champ-select/skin", methods=["PATCH"])
def set_skin():
  """Cambia la skin equipada en la selección de campeones."""
  payload = request.json or {}
  skin_id = payload.get("selectedSkinId")
  if skin_id is None:
    return jsonify({"ok": False, "error": "Falta selectedSkinId"}), 400

  data, code = lcu_request(
      "PATCH",
      "/lol-champ-select/v1/session/my-selection",
      {"selectedSkinId": int(skin_id)},
  )
  return jsonify({"ok": code in (200, 204), "data": data}), code


def ruta_recurso(rel_path):
  """Funciona tanto ejecutando el .py como compilado en .exe con PyInstaller."""
  base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
  return os.path.join(base_path, rel_path)


def cargar_icono():
  """Carga tu icono si existe; si no, crea un cuadro Hextech temporal."""
  ruta_img = ruta_recurso("icon.png")  # O icon.jpg
  if os.path.exists(ruta_img):
    return Image.open(ruta_img)
  # Fallback por si no has copiado la imagen al lado del script
  return Image.new("RGB", (64, 64), color=(10, 200, 185))


def abrir_consola(icon=None, item=None):
  """Abre la mini ventana de logs (o la trae al frente si ya está abierta)."""
  global console_window
  if console_window is not None:
    try:
      console_window.deiconify()
      console_window.lift()
      return
    except Exception:
      console_window = None

  def _crear_ventana():
    global console_window
    root = tk.Tk()
    console_window = root
    root.title("Rift Remote Bridge - Consola")
    root.geometry("620x360")
    root.configure(bg="#0A1428")

    text_area = scrolledtext.ScrolledText(
        root,
        bg="#091428",
        fg="#C8AA6E",
        insertbackground="#0AC8B9",
        font=("Consolas", 9),
        state="disabled",
    )
    text_area.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

    # Cargar el historial que se haya generado antes de abrir la ventana
    text_area.config(state="normal")
    for line in log_history:
      text_area.insert(tk.END, line)
    text_area.see(tk.END)
    text_area.config(state="disabled")

    def actualizar_logs():
      try:
        while True:
          msg = log_queue.get_nowait()
          text_area.config(state="normal")
          text_area.insert(tk.END, msg)
          text_area.see(tk.END)
          text_area.config(state="disabled")
      except queue.Empty:
        pass
      if root.winfo_exists():
        root.after(150, actualizar_logs)

    def al_cerrar():
      global console_window
      console_window = None
      root.destroy()

    root.protocol("WM_DELETE_WINDOW", al_cerrar)
    root.after(150, actualizar_logs)
    root.mainloop()

  threading.Thread(target=_crear_ventana, daemon=True).start()

def iniciar_flask():
  print("[OK] Iniciando servidor puente en el puerto 5000...")
  app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)


def salir(icon, item):
  icon.stop()
  os._exit(0)


if __name__ == "__main__":
  flask_thread = threading.Thread(target=iniciar_flask, daemon=True)
  flask_thread.start()

  udp_thread = threading.Thread(target=anunciar_ip_udp, daemon=True)
  udp_thread.start()

  # default=True hace que esta opción se ejecute al hacer doble clic en el icono
  menu = pystray.Menu(
      pystray.MenuItem("Abrir consola", abrir_consola, default=True),
      pystray.MenuItem("Estado: Activo", None, enabled=False),
      pystray.Menu.SEPARATOR,
      pystray.MenuItem("Salir", salir),
  )

  icon = pystray.Icon(
      "RiftRemoteBridge",
      cargar_icono(),
      "Rift Remote Bridge (Doble clic para consola)",
      menu,
  )
  icon.run()