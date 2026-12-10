import os
import sys
import functools

try:
  from achievements_static import STATIC_ACHIEVEMENTS
except ImportError:
  STATIC_ACHIEVEMENTS = {}

# Must run BEFORE importing webview so pythonnet finds the DLL and unblocks all bundled DLLs
if getattr(sys, "frozen", False):
  base_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))

  for fname in os.listdir(base_dir):
    if (
        fname.startswith("python3")
        and fname.endswith(".dll")
        and fname.lower() != "python3.dll"
    ):
      os.environ["PYTHONNET_PYDLL"] = os.path.join(base_dir, fname)
      break

  for root, _, files in os.walk(base_dir):
    for f in files:
      if f.lower().endswith(".dll"):
        zone_stream = os.path.join(root, f) + ":Zone.Identifier"
        if os.path.exists(zone_stream):
          try:
            os.remove(zone_stream)
          except OSError:
            pass

import base64
import ctypes
import datetime
import io
import json
import re
import threading
import time
import webview


APP_NAME = "Pithka's Achievement Viewer"


def resource_path(relative_path):
  base_path = getattr(sys, "_MEIPASS", os.path.abspath("."))
  return os.path.join(base_path, relative_path)


def get_app_version():
  # Show "Dev" when running inside IDLE Shell or uncompiled Python
  if "idlelib" in sys.modules or not getattr(sys, "frozen", False):
    return "Dev"

  # Parse ProductVersion or FileVersion from bundled version_info.txt
  version_file = resource_path("version_info.txt")
  if os.path.exists(version_file):
    with open(version_file, "r", encoding="utf-8") as f:
      content = f.read()
    match = re.search(
        r"StringStruct\s*\(\s*u?['\"](?:ProductVersion|FileVersion)['\"]\s*,\s*u?['\"]([^'\"]+)['\"]\s*\)",
        content,
    )
    if match:
      ver = match.group(1).strip()
      # Convert 4-part Windows version "1.0.0.0" -> "1.0.0" (keeps "1.0.0.1" intact)
      if ver.endswith(".0") and ver.count(".") == 3:
        ver = ver[:-2]
      return ver

  return "Unknown"


def get_window_title():
  version = get_app_version()
  if version == "Dev":
    return f"{APP_NAME} (Dev)"
  version_display = version if version.startswith("v") else f"v{version}"
  return f"{APP_NAME} {version_display}"


APP_VERSION = get_app_version()

# Force Windows taskbar to use your custom icon instead of the default Python/IDLE icon
ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
    f"sho.pithkasachievementviewer.{APP_VERSION}"
)


# Exact QR bitmask lists from Pithka's data/generateQR.lua
TRIAL_A = [1474, 1136, 1503, 1137, 1462, 1138, 1368, 1344, 1391, 1810, 1829, 1838, 1836, 2077, 2085, 2086, 2079, 2087, 2075, 2133, 2134, 2135, 2136, 2139, 2140, 2435, 2469, 2470, 2466, 2467, 2468]
TRIAL_B = [2734, 2736, 2737, 2739, 2740, 2746, 2987, 3005, 3006, 3007, 3003, 3004, 3244, 3250, 3251, 3252, 3248, 3249, 3560, 3566, 3567, 3568, 3564, 3565, 4015, 4021, 4022, 4023, 4019, 4020, 4268]
TRIAL_C = [4274, 4275, 4276, 4272, 4273, 4517, 4485]
DUNGEON_A = [1960, 1965, 1966, 2102, 1976, 1981, 1982, 1983, 2153, 2154, 2158, 2159, 2163, 2164, 2167, 2168, 2261, 2262, 2266, 2267, 2271, 2272, 2275, 2276, 2426, 2427, 2430, 2431, 2416, 2417, 2421]
DUNGEON_B = [2422, 2540, 2541, 2545, 2546, 2550, 2551, 2554, 2555, 2695, 2755, 2700, 2701, 2705, 2706, 2709, 2710, 2832, 2833, 2837, 2838, 2842, 2843, 2846, 2847, 3017, 3018, 3022, 3023, 3027, 3028]
DUNGEON_C = [3031, 3032, 3105, 3153, 3110, 3111, 3115, 3154, 3119, 3120, 3376, 3377, 3380, 3381, 3395, 3396, 3399, 3400, 3469, 3470, 3473, 3474, 3530, 3531, 3534, 3535, 3811, 3812, 3815, 3816, 3852]
DUNGEON_D = [3853, 3856, 3857, 4110, 4111, 4114, 4115, 4129, 4130, 4133, 4134, 2363, 2364, 2368, 4335, 4336, 4339, 4340, 4312, 4313, 4316, 4317]

QR_LOOKUP = {}
for name, lst in [
    ("ta", TRIAL_A), ("tb", TRIAL_B), ("tc", TRIAL_C),
    ("da", DUNGEON_A), ("db", DUNGEON_B), ("dc", DUNGEON_C), ("dd", DUNGEON_D)
]:
    for idx, ach_id in enumerate(lst):
        QR_LOOKUP[ach_id] = (name, idx)

WORLD_MAP = {
    "NA Megaserver": 1,
    "EU Megaserver": 2,
    "XB1live": 3,
    "XB1live-eu": 4,
    "PS4live": 5,
    "PS4live-eu": 6,
    "PTS": 7,
}


# ---------------- Lightweight Lua Table Parser ----------------
class LuaParser:
    def __init__(self, text):
        self.text = re.sub(r'--\[\[.*?\]\]', '', text, flags=re.DOTALL)
        self.text = re.sub(r'--[^\n]*', '', self.text)
        self.pos = 0
        self.length = len(self.text)

    def skip_ws(self):
        while self.pos < self.length and self.text[self.pos] in ' \t\r\n,':
            self.pos += 1

    def parse_string(self):
        quote = self.text[self.pos]
        self.pos += 1
        out = []
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch == '\\':
                self.pos += 1
                if self.pos < self.length:
                    out.append(self.text[self.pos])
                    self.pos += 1
            elif ch == quote:
                self.pos += 1
                break
            else:
                out.append(ch)
                self.pos += 1
        return ''.join(out)

    def parse_value(self):
        self.skip_ws()
        if self.pos >= self.length:
            return None
        ch = self.text[self.pos]
        if ch == '{':
            return self.parse_table()
        if ch in ('"', "'"):
            return self.parse_string()
        if ch == '[' and self.pos + 1 < self.length and self.text[self.pos + 1] == '[':
            self.pos += 2
            end = self.text.find(']]', self.pos)
            val = self.text[self.pos:end]
            self.pos = end + 2
            return val
        m = re.match(r'[^\s,}\]=]+', self.text[self.pos:])
        if not m:
            return None
        tok = m.group(0)
        self.pos += len(tok)
        if tok == 'true':
            return True
        if tok == 'false':
            return False
        if tok == 'nil':
            return None
        try:
            return int(tok) if '.' not in tok else float(tok)
        except ValueError:
            return tok

    def parse_table(self):
        self.pos += 1  # skip '{'
        arr = []
        obj = {}
        is_dict = False
        while self.pos < self.length:
            self.skip_ws()
            if self.pos >= self.length:
                break
            if self.text[self.pos] == '}':
                self.pos += 1
                break
            if self.text[self.pos] == '[':
                is_dict = True
                self.pos += 1
                key = self.parse_value()
                self.skip_ws()
                if self.pos < self.length and self.text[self.pos] == ']':
                    self.pos += 1
                self.skip_ws()
                if self.pos < self.length and self.text[self.pos] == '=':
                    self.pos += 1
                val = self.parse_value()
                obj[key] = val
            else:
                m = re.match(r'([A-Za-z_][A-Za-z0-9_]*)\s*=', self.text[self.pos:])
                if m:
                    is_dict = True
                    key = m.group(1)
                    self.pos += m.end()
                    val = self.parse_value()
                    obj[key] = val
                else:
                    val = self.parse_value()
                    arr.append(val)
        if is_dict:
            for idx, v in enumerate(arr, start=1):
                obj[idx] = v
            return obj
        return arr


def parse_lua_assignment(filepath, var_name):
    if not os.path.exists(filepath):
        return {}
    with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
        content = f.read()
    for m in re.finditer(re.escape(var_name) + r'\s*=\s*\{', content):
        brace = m.end() - 1
        parser = LuaParser(content[brace:])
        res = parser.parse_table()
        if res:
            return res
    return {}


# ---------------- QR Code Builder ----------------
def pithka_checksum(qr_string: str) -> int:
    b = qr_string.encode('utf-8')
    s = b[0]
    for byte in b[1:]:
        s = ((s << 5) + byte) % 2147483648
    return s


def build_pithka_qr_string(screen_name, account, server, rows, completed_set, gf_attempts):
    today = datetime.datetime.now().strftime("%Y%m%d")
    world_id = WORLD_MAP.get(server, server)
    values = ["PAT", "v5", f"gf_{gf_attempts}", account, today, str(world_id)]
    masks = {"ta": 0, "tb": 0, "tc": 0, "da": 0, "db": 0, "dc": 0, "dd": 0}

    def add_mask(ach_id):
        if isinstance(ach_id, int) and ach_id in completed_set:
            if ach_id in QR_LOOKUP:
                m_name, shift = QR_LOOKUP[ach_id]
                masks[m_name] |= (1 << shift)
            else:
                values.append(str(ach_id))

    if screen_name == "Starter Dungeons":
        filtered = [r for r in rows if r.get("TYPE") in ("baseDungeon-wI", "baseDungeon-noI")]
    elif screen_name == "4 Man Trifectas":
        filtered = [r for r in rows if r.get("TYPE") == "triDungeon" or r.get("ABBV") == "BRP"]
    elif screen_name == "Trials":
        filtered = [r for r in rows if r.get("TYPE") == "trial"]
    else:  # All Scores and Tris
        filtered = [r for r in rows if r.get("TYPE") in ("trial", "arena", "endless", "triDungeon")]

    for row in filtered:
        rtype = row.get("TYPE")
        if rtype in ("baseDungeon-wI", "baseDungeon-noI"):
            hm = row.get("HM")
            vet = row.get("VET")
            if isinstance(hm, int) and hm in completed_set:
                values.append(str(hm))
            elif isinstance(vet, int) and vet in completed_set:
                values.append(str(vet))
        elif screen_name == "All Scores and Tris":
            add_mask(row.get("TRI"))
        else:
            for field in ("EXT", "TRI", "HM", "PHM2", "PHM1", "VET", "CHA"):
                add_mask(row.get(field))

    for prefix, val in masks.items():
        if val != 0:
            values.append(f"{prefix}{val}")

    raw = ",".join(values)
    cs = pithka_checksum(raw)
    return f"{raw},{cs}"

@functools.lru_cache(maxsize=32)
def qr_to_base64_png(qr_text: str) -> str:
    import qrcode
    # LibQRCode uses error correction level 2 (ERROR_CORRECT_M)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(qr_text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------- Path & Config Management ----------------
POINTER_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PithkaViewer")
POINTER_FILE = os.path.join(POINTER_DIR, "savedvars_location.json")


import winreg

TARGET_SV_FILES = ("PithkaViewerSync.lua", "PithkaAchievementTracker.lua")


def get_windows_documents_dir():
  try:
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
    ) as key:
      val, _ = winreg.QueryValueEx(key, "Personal")
      return os.path.expandvars(val)
  except Exception:
    return os.path.join(os.path.expanduser("~"), "Documents")


def has_valid_sv(directory):
  return any(
      os.path.exists(os.path.join(directory, fname))
      for fname in TARGET_SV_FILES
  )


def find_saved_variables_dir():
  # 1. Check saved pointer if user previously chose a custom directory
  if os.path.exists(POINTER_FILE):
    try:
      with open(POINTER_FILE, "r", encoding="utf-8") as f:
        saved_dir = json.load(f).get("saved_vars_dir")
      if saved_dir and has_valid_sv(saved_dir):
        return saved_dir
    except Exception:
      pass

  # 2. Check standard ESO locations (Registry Documents, Local Documents, OneDrive, live & liveeu)
  home = os.path.expanduser("~")
  doc_roots = list(
      dict.fromkeys([
          get_windows_documents_dir(),
          os.path.join(home, "Documents"),
          os.path.join(home, "OneDrive", "Documents"),
      ])
  )

  for doc_root in doc_roots:
    for server in ("live", "liveeu"):
      path = os.path.join(
          doc_root, "Elder Scrolls Online", server, "SavedVariables"
      )
      if has_valid_sv(path):
        return path

  # 3. Fallback folder picker dialog
  import tkinter as tk
  from tkinter import filedialog
  root = tk.Tk()
  root.withdraw()
  root.attributes("-topmost", True)
  chosen = filedialog.askdirectory(title="Select your ESO SavedVariables Folder")
  root.destroy()
  if chosen and os.path.isdir(chosen):
    os.makedirs(POINTER_DIR, exist_ok=True)
    with open(POINTER_FILE, "w", encoding="utf-8") as f:
      json.dump({"saved_vars_dir": chosen}, f, indent=2)
    return chosen
  return None


# ---------------- Backend API Exposed to WebView ----------------
class ViewerAPI:
    def __init__(self, sv_dir):
        sv_dir = os.path.normpath(sv_dir)
        self.sv_dir = sv_dir
        self.config_path = os.path.join(sv_dir, "PithkaViewer_config.json")
        self.pithka_lua = os.path.join(sv_dir, "PithkaAchievementTracker.lua")
        self.sync_lua = os.path.join(sv_dir, "PithkaViewerSync.lua")
        self.ach_db_lua = os.path.join(os.path.dirname(sv_dir), "AddOns", "PithkaAchievementTracker", "data", "achievements.lua")
        self.config = self.load_config()
        self._window = None
        self._lua_cache = {}
        self._cache_lock = threading.Lock()

    def get_cached_lua(self, filepath, var_name):
        if not os.path.exists(filepath):
            return {}
        mtime = os.path.getmtime(filepath)
        cache_key = (filepath, var_name)
        with self._cache_lock:
            cached = self._lua_cache.get(cache_key)
            if cached and cached[0] == mtime:
                return cached[1]
            parsed = parse_lua_assignment(filepath, var_name)
            self._lua_cache[cache_key] = (mtime, parsed)
            return parsed

    def load_config(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {
            "window": {"x": 160, "y": 100, "width": 1160, "height": 760},
            "last_server": "Default",
            "last_account": "",
            "last_tab": "Trials",
        }

    def save_config(self):
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2)
        except Exception:
            pass

    def update_selection(self, server, account, tab):
        self.config["last_server"] = server
        self.config["last_account"] = account
        self.config["last_tab"] = tab
        self.save_config()

    def get_dashboard_data(self, server=None, account=None, tab=None):
      def resolve_sv_path(base_path, target_server):
        if not base_path:
          return base_path
        p = str(base_path)
        if target_server == "EU Megaserver":
          eu_p = p.replace("\\live\\", "\\liveeu\\").replace("/live/", "/liveeu/")
          return eu_p if os.path.exists(eu_p) else p
        return p.replace("\\liveeu\\", "\\live\\").replace("/liveeu/", "/live/")


      server = server or self.config.get("last_server")
      if server in (None, "Default", "globalDetails"):
        server = "NA Megaserver"

      pithka_path = resolve_sv_path(self.pithka_lua, server)
      sync_path = resolve_sv_path(self.sync_lua, server)

      pithka_vars = self.get_cached_lua(pithka_path, "PithkaSavedVariables")
      sync_vars = self.get_cached_lua(sync_path, "PithkaViewerSyncVars")
      ach_db_raw = self.get_cached_lua(self.ach_db_lua, "PITHKA.data.achievements")

      if isinstance(ach_db_raw, list):
        rows = [r for r in ach_db_raw if isinstance(r, dict)]
      elif isinstance(ach_db_raw, dict):
        rows = [
            ach_db_raw[k]
            for k in sorted(ach_db_raw.keys())
            if isinstance(k, int) and isinstance(ach_db_raw[k], dict)
        ]
      else:
        rows = list()

      server_set = {"NA Megaserver", "EU Megaserver"}
      if isinstance(sync_vars, dict):
        server_set.update(
            k
            for k in sync_vars.keys()
            if isinstance(k, str)
            and isinstance(sync_vars[k], dict)
            and k not in ("Default", "globalDetails")
        )
      servers = sorted(server_set)

      if server not in servers:
        server = "NA Megaserver"

      pithka_server_key = "Default"
      if isinstance(pithka_vars, dict):
        if isinstance(pithka_vars.get(server), dict):
          pithka_server_key = server
        elif isinstance(pithka_vars.get("Default"), dict):
          pithka_server_key = "Default"

      # Resolve sync server block (checks exact server name first, falls back to "Default" for NA)
      sync_server_block = {}
      if isinstance(sync_vars, dict):
        if isinstance(sync_vars.get(server), dict):
          sync_server_block = sync_vars[server]
        elif server == "NA Megaserver" and isinstance(
            sync_vars.get("Default"), dict
        ):
          sync_server_block = sync_vars["Default"]

      account_set = set()
      if isinstance(pithka_vars, dict) and isinstance(
          pithka_vars.get(pithka_server_key), dict
      ):
        account_set.update(
            k for k in pithka_vars[pithka_server_key].keys()
            if isinstance(k, str) and k.startswith("@")
        )
      if isinstance(sync_server_block, dict):
        account_set.update(
            k for k in sync_server_block.keys()
            if isinstance(k, str) and k.startswith("@")
        )
      accounts = sorted(account_set)

      account = account or self.config.get("last_account")
      if account not in accounts:
        account = accounts[0] if accounts else "@Unknown"

      tab = tab or self.config.get("last_tab") or "Trials"
      self.update_selection(server, account, tab)

      acc_data = (
          pithka_vars.get(pithka_server_key, {}).get(account, {}).get("$AccountWide", {})
      )
      scores_map = acc_data.get("scores", {}) if isinstance(acc_data, dict) else {}
      gf_attempts = (
          acc_data.get("groupFinderUsage", {}).get("joiningAttempts", 0)
          if isinstance(acc_data, dict)
          else 0
      )

      # Resolve sync data strictly for the selected account on the selected server
      # Check "NA Megaserver" BEFORE "Default" so fresh NA data is never shadowed by old "Default" data
      sync_acc = {}
      if isinstance(sync_vars, dict):
        candidate_servers = ["NA Megaserver", "Default"] if server == "NA Megaserver" else [server]
        for srv_key in candidate_servers:
          srv_block = sync_vars.get(srv_key)
          if isinstance(srv_block, dict) and isinstance(srv_block.get(account), dict):
            aw = srv_block[account].get("$AccountWide")
            if isinstance(aw, dict) and (isinstance(aw.get("progress"), dict) or isinstance(aw.get("completed"), dict)):
              sync_acc = aw
              break

      completed_dict = (
          sync_acc.get("completed", {}) if isinstance(sync_acc, dict) else {}
      )
      completed_set = (
          {int(k) for k, v in completed_dict.items() if v is True}
          if isinstance(completed_dict, dict)
          else set()
      )

      acc_progress = (
          sync_acc.get("progress", {}) if isinstance(sync_acc, dict) else {}
      )
      sv_details = (
          sync_vars.get("globalDetails", {}) if isinstance(sync_vars, dict) else {}
      )
      global_details = {**STATIC_ACHIEVEMENTS, **sv_details}



      details_map = {}
      if isinstance(global_details, dict):
        for k, v in global_details.items():
          if not isinstance(v, dict):
            continue
          ach_id = int(k)
          is_ach_done = ach_id in completed_set
          ach_prog = acc_progress.get(ach_id) or acc_progress.get(str(ach_id)) or {}

          crit_raw = v.get("criteria", [])
          if isinstance(crit_raw, dict):
            crit_items = [
                crit_raw[ck]
                for ck in sorted(crit_raw.keys(), key=lambda x: int(x))
                if isinstance(crit_raw[ck], dict)
            ]
          elif isinstance(crit_raw, list):
            crit_items = crit_raw
          else:
            crit_items = []

          crit_list = []
          for idx, item in enumerate(crit_items, start=1):
            c_idx = item.get("index", idx)
            if is_ach_done:
              comp, req = 1, 1
            elif isinstance(ach_prog, dict) and c_idx in ach_prog:
              pair = ach_prog[c_idx]
              if isinstance(pair, dict):
                comp, req = pair.get(1, 0), pair.get(2, 1)
              elif isinstance(pair, list) and len(pair) >= 2:
                comp, req = pair[0], pair[1]
              else:
                comp, req = 0, 1
            else:
              comp, req = 0, 1

            crit_list.append({
                "description": item.get("description", ""),
                "completed": comp,
                "required": req,
            })

          details_map[str(k)] = {
              "name": v.get("name", ""),
              "description": v.get("description", ""),
              "criteria": crit_list,
          }

        has_sync = bool(sync_path) and os.path.exists(sync_path) and (
          len(completed_set) > 0 or (isinstance(sync_acc, dict) and bool(sync_acc))
      )


      # Compute top score per dungeon/trial abbreviation
      top_scores = {}
      if isinstance(scores_map, dict):
        for abbv, char_scores in scores_map.items():
          if isinstance(char_scores, dict) and char_scores:
            best_char = max(
                char_scores.items(),
                key=lambda x: x[1] if isinstance(x[1], (int, float)) else 0,
            )
            top_scores[abbv] = {"score": best_char[1], "char": best_char[0]}

      qr_str = build_pithka_qr_string(
          tab, account, server, rows, completed_set, gf_attempts
      )
      qr_b64 = qr_to_base64_png(qr_str)

      return {
          "servers": servers,
          "accounts": accounts,
          "selectedServer": server,
          "selectedAccount": account,
          "selectedTab": tab,
          "rows": rows,
          "completedIds": list(completed_set),
          "details": details_map,
          "topScores": top_scores,
          "qrBase64": qr_b64,
          "qrString": qr_str,
          "hasSync": has_sync,
      }
      
    def export_current_png(self):
        import tkinter as tk
        from tkinter import filedialog
        from PIL import Image, ImageDraw, ImageFont

        data = self.get_dashboard_data(
            self.config.get("last_server"),
            self.config.get("last_account"),
            self.config.get("last_tab"),
        )
        tab = data["selectedTab"]
        account = data["selectedAccount"]
        server = data["selectedServer"]
        rows = data["rows"]
        done = set(data["completedIds"])
        top_scores = data["topScores"]

        clean_tab = re.sub(r"\s+", "_", tab)
        default_filename = f"Pithka_{account}_{clean_tab}.png"

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        save_path = filedialog.asksaveasfilename(
            title="Save Pithka Achievement Screenshot",
            initialfile=default_filename,
            defaultextension=".png",
            filetypes=[("PNG Image", "*.png")],
        )
        root.destroy()
        if not save_path:
            return False

        # Load crisp Windows Segoe UI fonts (fallback to default if unavailable)
        def get_font(size, bold=False):
            font_name = "segoeuib.ttf" if bold else "segoeui.ttf"
            font_path = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", font_name)
            try:
                return ImageFont.truetype(font_path, size)
            except Exception:
                return ImageFont.load_default()

        f_title = get_font(22, bold=True)
        f_sub = get_font(15, bold=False)
        f_hdr = get_font(13, bold=True)
        f_row = get_font(14, bold=False)
        f_row_b = get_font(14, bold=True)
        f_small = get_font(12, bold=False)

        # Colors matching Pithka's dark frame
        BG = (10, 10, 13)
        SIDE_BG = (13, 13, 17)
        BORDER = (94, 79, 53)
        DIVIDER = (45, 38, 26)
        GOLD = (230, 198, 119)
        TRI_GOLD = (245, 197, 66)
        DONE_GREEN = (92, 214, 92)
        MISS_GRAY = (85, 85, 98)
        NA_GRAY = (45, 45, 55)
        TEXT_MAIN = (226, 221, 208)
        TEXT_MUTED = (140, 132, 116)
        SCORE_BLUE = (136, 184, 232)

        # Build rows for active tab
        if tab == "Trials":
            tab_rows = [r for r in rows if r.get("TYPE") == "trial"]
            table_w = 935
            row_h = 26
            table_h = 85 + len(tab_rows) * row_h
        elif tab == "4 Man Trifectas":
            tri_d = [r for r in rows if r.get("TYPE") == "triDungeon"]
            brp = [r for r in rows if r.get("ABBV") == "BRP"]
            tab_rows = tri_d + brp
            table_w = 860
            row_h = 24
            table_h = 85 + len(tab_rows) * row_h
        elif tab == "Starter Dungeons":
            starter = [r for r in rows if r.get("TYPE") in ("baseDungeon-wI", "baseDungeon-noI")]
            mid = (len(starter) + 1) // 2
            left_s, right_s = starter[:mid], starter[mid:]
            table_w = 780
            row_h = 25
            table_h = 85 + len(left_s) * row_h
        else:  # All Scores and Tris
            trials = [r for r in rows if r.get("TYPE") == "trial"]
            arenas = [r for r in rows if r.get("TYPE") == "arena"]
            endless = [r for r in rows if r.get("TYPE") == "endless"]
            tri_d = [r for r in rows if r.get("TYPE") == "triDungeon"]
            left_count = len(trials) + len(arenas) + len(endless) + 3
            right_count = len(tri_d) + 1
            table_w = 880
            row_h = 23
            table_h = 85 + max(left_count, right_count) * row_h

        qr_tray_w = 340
        W = table_w + qr_tray_w
        H = max(560, table_h + 24)

        img = Image.new("RGB", (W, H), BG)
        draw = ImageDraw.Draw(img)

        # Outer gold frame & QR tray background
        draw.rectangle([0, 0, W - 1, H - 1], outline=BORDER, width=2)
        draw.rectangle([table_w, 2, W - 3, H - 3], fill=SIDE_BG)
        draw.line([(table_w, 0), (table_w, H)], fill=BORDER, width=1)

        # Header
        today_str = datetime.datetime.now().strftime("%b %d, %Y")
        draw.text((20, 14), tab, fill=GOLD, font=f_title)
        acc_text = f"{account} ({server}) — {today_str}"
        bbox = draw.textbbox((0, 0), acc_text, font=f_sub)
        draw.text((table_w - 20 - (bbox[2] - bbox[0]), 20), acc_text, fill=(184, 175, 158), font=f_sub)
        draw.line([(20, 46), (table_w - 20, 46)], fill=BORDER, width=1)

        def draw_status(x, y, ach_id, label, is_tri=False):
            if not ach_id:
                draw.text((x, y), "—", fill=NA_GRAY, font=f_row)
            elif ach_id in done:
                col = TRI_GOLD if is_tri else DONE_GREEN
                draw.text((x, y), f"✓ {label or 'Clear'}", fill=col, font=f_row_b if is_tri else f_row)
            else:
                draw.text((x, y), f"✗ {label or '—'}", fill=MISS_GRAY, font=f_row)

        y = 54
        if tab == "Trials":
            cols = [(20, "TAG"), (72, "TRIAL"), (245, "VET"), (310, "HM 1"), (405, "HM 2"), (500, "HM 3 / FINAL"), (615, "TRIFECTA"), (805, "SCORE")]
            for cx, title in cols:
                draw.text((cx, y), title, fill=GOLD, font=f_hdr)
            y += 22
            draw.line([(20, y), (table_w - 20, y)], fill=DIVIDER, width=1)
            y += 5
            for r in tab_rows:
                draw.text((20, y), r.get("ABBV", ""), fill=TEXT_MUTED, font=f_row_b)
                draw.text((72, y), r.get("NAME", ""), fill=TEXT_MAIN, font=f_row)
                draw_status(245, y, r.get("VET"), "Vet")
                draw_status(310, y, r.get("PHM1"), r.get("PHM1NAME") or "HM 1")
                draw_status(405, y, r.get("PHM2"), r.get("PHM2NAME") or "HM 2")
                draw_status(500, y, r.get("HM"), r.get("HMNAME") or "HM")
                draw_status(615, y, r.get("TRI"), r.get("TRINAME"), is_tri=True)
                sc = top_scores.get(r.get("ABBV"))
                score_str = f"{sc['score']:,}" if sc else "—"
                sb = draw.textbbox((0, 0), score_str, font=f_row)
                draw.text((855 - (sb[2] - sb[0]), y), score_str, fill=SCORE_BLUE if sc else NA_GRAY, font=f_row)
                y += row_h
                draw.line([(20, y - 3), (table_w - 20, y - 3)], fill=(24, 24, 30), width=1)

        elif tab == "4 Man Trifectas":
            cols = [(20, "TAG"), (72, "DUNGEON / ARENA"), (255, "VET"), (320, "HM"), (385, "SPEED"), (465, "NO DEATH"), (555, "CHALLENGER"), (665, "TRIFECTA")]
            for cx, title in cols:
                draw.text((cx, y), title, fill=GOLD, font=f_hdr)
            y += 22
            draw.line([(20, y), (table_w - 20, y)], fill=DIVIDER, width=1)
            y += 5
            for r in tab_rows:
                draw.text((20, y), r.get("ABBV", ""), fill=TEXT_MUTED, font=f_row_b)
                draw.text((72, y), r.get("NAME", ""), fill=TEXT_MAIN, font=f_row)
                draw_status(255, y, r.get("VET"), "Vet")
                draw_status(320, y, r.get("HM"), "HM")
                draw_status(385, y, r.get("SR"), "Speed")
                draw_status(465, y, r.get("ND"), "ND")
                draw_status(555, y, r.get("CHA"), "Challenger")
                draw_status(665, y, r.get("TRI"), r.get("TRINAME"), is_tri=True)
                y += row_h
                draw.line([(20, y - 3), (table_w - 20, y - 3)], fill=(24, 24, 30), width=1)

        elif tab == "Starter Dungeons":
            for offset_x, sub_rows in [(20, left_s), (table_w // 2 + 10, right_s)]:
                sy = y
                draw.text((offset_x, sy), "TAG", fill=GOLD, font=f_hdr)
                draw.text((offset_x + 50, sy), "DUNGEON", fill=GOLD, font=f_hdr)
                draw.text((offset_x + 245, sy), "VET", fill=GOLD, font=f_hdr)
                draw.text((offset_x + 305, sy), "HM", fill=GOLD, font=f_hdr)
                sy += 22
                for r in sub_rows:
                    draw.text((offset_x, sy), r.get("ABBV", ""), fill=TEXT_MUTED, font=f_row_b)
                    draw.text((offset_x + 50, sy), r.get("NAME", ""), fill=TEXT_MAIN, font=f_row)
                    draw_status(offset_x + 245, sy, r.get("VET"), "Vet")
                    draw_status(offset_x + 305, sy, r.get("HM"), "HM")
                    sy += row_h
                    draw.line([(offset_x, sy - 3), (offset_x + 355, sy - 3)], fill=(24, 24, 30), width=1)
            draw.line([(table_w // 2, 54), (table_w // 2, H - 20)], fill=DIVIDER, width=1)

        else:  # All Scores and Tris
            ly = y
            for sec_title, sec_rows in [("TRIALS", trials), ("ARENAS", arenas), ("INFINITE ARCHIVE", endless)]:
                draw.text((20, ly), sec_title, fill=GOLD, font=f_hdr)
                ly += 20
                for r in sec_rows:
                    draw.text((20, ly), r.get("ABBV", ""), fill=TEXT_MUTED, font=f_row_b)
                    draw.text((68, ly), r.get("NAME", ""), fill=TEXT_MAIN, font=f_row)
                    sc = top_scores.get(r.get("ABBV"))
                    draw.text((235, ly), f"{sc['score']:,}" if sc else "—", fill=SCORE_BLUE if sc else NA_GRAY, font=f_row)
                    draw_status(310, ly, r.get("TRI"), r.get("TRINAME"), is_tri=True)
                    ly += row_h

            rx = 485
            draw.line([(rx - 12, 54), (rx - 12, H - 20)], fill=DIVIDER, width=1)
            ry = y
            draw.text((rx, ry), "4-MAN TRIFECTA DUNGEONS", fill=GOLD, font=f_hdr)
            ry += 20
            for r in tri_d:
                draw.text((rx, ry), r.get("ABBV", ""), fill=TEXT_MUTED, font=f_row_b)
                draw.text((rx + 48, ry), r.get("NAME", ""), fill=TEXT_MAIN, font=f_row)
                draw_status(rx + 215, ry, r.get("TRI"), r.get("TRINAME"), is_tri=True)
                ry += row_h

        # Paste crisp QR code into right tray
        qr_bytes = base64.b64decode(data["qrBase64"])
        qr_img = Image.open(io.BytesIO(qr_bytes)).convert("RGB").resize((280, 280), Image.Resampling.NEAREST)
        qr_x = table_w + (qr_tray_w - 280) // 2
        qr_y = (H - 340) // 2
        draw.rectangle([qr_x - 6, qr_y - 6, qr_x + 286, qr_y + 286], fill=(255, 255, 255), outline=BORDER, width=2)
        img.paste(qr_img, (qr_x, qr_y))

        draw.text((table_w + 35, qr_y + 300), "Used by discord bot ESOClearsBot", fill=(158, 150, 134), font=f_small)
        draw.text((table_w + 78, H - 30), "Pithka's Achievement Tracker", fill=(94, 86, 70), font=f_small)

        img.save(save_path, "PNG")
        return True

    def save_png_export(self, data_url: str, default_filename: str):
        import tkinter as tk
        from tkinter import filedialog
        from PIL import Image, ImageDraw, ImageFont
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        save_path = filedialog.asksaveasfilename(
            title="Save Pithka Achievement Screenshot",
            initialfile=default_filename,
            defaultextension=".png",
            filetypes=[("PNG Image", "*.png")],
        )
        root.destroy()
        if not save_path:
            return False
        _, encoded = data_url.split(",", 1)
        with open(save_path, "wb") as f:
            f.write(base64.b64decode(encoded))
        return True


# ---------------- Embedded HTML/CSS/JS Matching Pithka's UI ----------------
HTML_UI = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Pithka's Achievement Tracker</title>
  
<style>
  * { box-sizing: border-box; user-select: none; }
  body {
    margin: 0;
    background: #08080a;
    color: #d8d3c5;
    font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }
  /* Top Control Bar (Outside PNG capture area) */
  .toolbar {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 16px;
    background: #121216;
    border-bottom: 1px solid #3a3222;
  }
  .toolbar label { font-size: 12px; color: #a89f8c; text-transform: uppercase; letter-spacing: 0.5px; }
  .toolbar select, .toolbar button {
    background: #1b1b22;
    color: #e6dec8;
    border: 1px solid #5c4d32;
    padding: 5px 10px;
    font-size: 13px;
    border-radius: 3px;
    cursor: pointer;
  }
  .toolbar button:hover { background: #2b271e; border-color: #c5a059; }
  .toolbar .spacer { flex: 1; }
  .sync-badge { font-size: 12px; color: #7ac77a; }
  .sync-warn { font-size: 12px; color: #e09f3e; }

  /* Main In-Game Pithka Window Wrapper */
  .workspace {
    flex: 1;
    display: flex;
    justify-content: flex-start;
    align-items: flex-start;
    padding: 12px;
    overflow: auto;
  }
  #capture-frame {
    margin: auto;
    display: flex;
    background: rgba(10, 10, 13, 0.96);
    border: 1px solid #5e4f35;
    box-shadow: 0 0 0 1px #1e1a12, 0 12px 32px rgba(0,0,0,0.85);
    min-width: 1120px;
  }

  /* Left Vertical 3 Tabs */
  .side-tabs {
    display: flex;
    flex-direction: column;
    width: 42px;
    background: #0d0d11;
    border-right: 1px solid #4a3e28;
  }
  .side-tab {
    flex: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    writing-mode: vertical-rl;
    transform: rotate(180deg);
    font-size: 13px;
    font-weight: 600;
    letter-spacing: 1px;
    color: #8c826e;
    border-bottom: 1px solid #2d261a;
    cursor: pointer;
    padding: 10px 0;
    transition: all 0.15s;
  }
  .side-tab:hover { color: #e8dcc0; background: #18161c; }
  .side-tab.active {
    color: #f5d78e;
    background: #1d1a14;
    border-left: 3px solid #d4af37;
  }

  /* Center Table Area */
  .main-panel {
    flex: 1;
    padding: 14px 18px;
    display: flex;
    flex-direction: column;
  }
  .header-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    border-bottom: 1px solid #4a3e28;
    padding-bottom: 6px;
    margin-bottom: 10px;
  }
  .header-title {
    font-size: 18px;
    font-weight: 700;
    color: #e6c677;
    letter-spacing: 0.6px;
  }
  .header-account {
    font-size: 14px;
    color: #b8af9e;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  th {
    text-align: left;
    color: #c7b282;
    font-weight: 600;
    padding: 5px 8px;
    border-bottom: 1px solid #3c3221;
    font-size: 12px;
    text-transform: uppercase;
  }
  td {
    padding: 4px 8px;
    border-bottom: 1px solid #1b1b22;
  }
  tr:hover td { background: rgba(255, 235, 180, 0.04); }
  .abbv { color: #8c8474; font-weight: 600; width: 48px; }
  .name { color: #e2ddd0; font-weight: 500; width: 185px; }
  .cell-done { color: #5cd65c; font-weight: 600; }
  .cell-tri  { color: #f5c542; font-weight: 700; text-shadow: 0 0 6px rgba(245,197,66,0.35); }
  .cell-miss { color: #454550; }
  .cell-na   { color: #24242b; }
  .score-col { color: #88b8e8; text-align: right; font-variant-numeric: tabular-nums; }

  /* Right QR Export Tray */
  /* Right QR Export Tray */
  /* Right QR Export Tray */
  .qr-tray {
    width: 365px;
    background: #0d0d11;
    border-left: 1px solid #4a3e28;
    padding: 20px 18px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
  }
  .qr-box {
    background: #ffffff;
    padding: 10px;
    border: 2px solid #5e4f35;
    width: 320px;
    height: 320px;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .qr-box img { width: 100%; height: 100%; image-rendering: pixelated; }
  .qr-caption {
    margin-top: 12px;
    font-size: 11.5px;
    line-height: 1.4;
    color: #9e9686;
  }
  .watermark {
    margin-top: auto;
    font-size: 11px;
    color: #5e5646;
  }
/* Achievement Criteria Mouseover Tooltip */
  .ach-cell { cursor: help; }
  .ach-cell:hover { text-decoration: underline dotted rgba(230, 198, 119, 0.7); }

  #achTooltip {
    position: fixed;
    display: none;
    z-index: 9999;
    max-width: 340px;
    background: rgba(14, 14, 18, 0.98);
    border: 1px solid #c5a059;
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.9);
    padding: 10px 12px;
    border-radius: 4px;
    pointer-events: none;
    color: #e2ddd0;
    font-size: 12.5px;
    line-height: 1.4;
  }
  #achTooltip .tt-title {
    color: #f5d78e;
    font-weight: 700;
    font-size: 13.5px;
    margin-bottom: 4px;
    border-bottom: 1px solid #3c3221;
    padding-bottom: 4px;
  }
  #achTooltip .tt-status {
    font-size: 11px;
    font-weight: 600;
    margin-bottom: 6px;
  }
  #achTooltip .tt-status.done { color: #5cd65c; }
  #achTooltip .tt-status.miss { color: #e09f3e; }
  #achTooltip .tt-desc {
    color: #cfc8b8;
    margin-bottom: 6px;
  }
  #achTooltip .tt-criteria {
    list-style: none;
    margin: 6px 0 0 0;
    padding: 6px 0 0 0;
    border-top: 1px solid #2d261a;
    font-size: 12px;
  }
  #achTooltip .tt-criteria li { margin-bottom: 3px; }
  #achTooltip .crit-done { color: #7ac77a; }
  #achTooltip .crit-miss { color: #9e9686; }
</style>
</head>
<body>

<div class="toolbar">
  <label>Server</label>
  <select id="serverSelect" onchange="onSelectionChange()"></select>

  <label>Account</label>
  <select id="accountSelect" onchange="onSelectionChange()"></select>

  <span id="syncStatus" class="sync-badge"></span>
  <div class="spacer"></div>
  <button onclick="exportPNG()">Save as PNG</button>
</div>

<div class="workspace">
  <div id="capture-frame">
    <div class="side-tabs">
      <div class="side-tab" data-tab="Trials" onclick="switchTab('Trials')">Trials</div>
      <div class="side-tab" data-tab="4 Man Trifectas" onclick="switchTab('4 Man Trifectas')">4 Man Trifectas</div>
      <div class="side-tab" data-tab="Starter Dungeons" onclick="switchTab('Starter Dungeons')">Starter Dungeons</div>
      <div class="side-tab" data-tab="All Scores and Tris" onclick="switchTab('All Scores and Tris')">All Scores and Tris</div>
    </div>

    <div class="main-panel">
      <div class="header-row">
        <div class="header-title" id="panelTitle">Trials</div>
        <div class="header-account" id="panelAccount">@Account — Default</div>
      </div>
      <div id="tableContainer"></div>
    </div>

    <div class="qr-tray">
      <div class="qr-box">
        <img id="qrImage" src="" alt="Pithka QR">
      </div>
      <div class="qr-caption">
        Used by discord bot ESOClearsBot to auto update clears.
      </div>
      <div class="watermark">Pithka's Achievement Tracker</div>
    </div>
  </div>
</div>
<div id="achTooltip"></div>
<script>
let currentState = null;

function render(data) {
  currentState = data;

  const srvSel = document.getElementById('serverSelect');
  srvSel.innerHTML = data.servers.map(s =>
    `<option value="${s}" ${s === data.selectedServer ? 'selected' : ''}>${s === 'Default' ? 'NA Megaserver (Default)' : s}</option>`
  ).join('');

  const accSel = document.getElementById('accountSelect');
  accSel.innerHTML = data.accounts.map(a =>
    `<option value="${a}" ${a === data.selectedAccount ? 'selected' : ''}>${a}</option>`
  ).join('');

  document.querySelectorAll('.side-tab').forEach(el => {
    el.classList.toggle('active', el.dataset.tab === data.selectedTab);
  });

  const serverLabel = data.selectedServer === 'Default' ? 'NA Megaserver' : data.selectedServer;
  const todayStr = new Date().toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
  document.getElementById('panelTitle').textContent = data.selectedTab;
  document.getElementById('panelAccount').textContent = `${data.selectedAccount} (${serverLabel}) — ${todayStr}`;
  document.getElementById('qrImage').src = 'data:image/png;base64,' + data.qrBase64;

  const badge = document.getElementById('syncStatus');
  if (data.hasSync) {
    badge.className = 'sync-badge';
    badge.textContent = `● Synced (${data.completedIds.length} achievements)`;
  } else {
    badge.className = 'sync-warn';
    badge.textContent = '⚠ Log into ESO once with PithkaViewerSync enabled';
  }

  renderTable(data);
}

function renderTable(data) {
  const done = new Set(data.completedIds);
  const tab = data.selectedTab;
  const rows = data.rows;

  const checkCell = (id, label, isTri = false, extraStyle = '') => {
    if (!id) return `<td class="cell-na" style="${extraStyle}">—</td>`;
    const cls = done.has(id) ? (isTri ? 'cell-tri' : 'cell-done') : 'cell-miss';
    const text = done.has(id) ? `✔ ${label || 'Clear'}` : `✘ ${label || '—'}`;
    return `<td class="${cls} ach-cell" data-ach-id="${id}" style="${extraStyle}">${text}</td>`;
  };

  let html = '<table><thead><tr>';
  if (tab === 'Trials') {
    html += '<th>Tag</th><th>Trial</th><th>Vet</th><th>HM 1</th><th>HM 2</th><th>HM 3 / Final</th><th>Trifecta</th><th>Extra</th><th style="text-align:right">Top Score</th></tr></thead><tbody>';
    rows.filter(r => r.TYPE === 'trial').forEach(r => {
      const sc = data.topScores[r.ABBV];
      html += `<tr>
        <td class="abbv">${r.ABBV}</td>
        <td class="name">${r.NAME}</td>
        ${checkCell(r.VET, 'Vet')}
        ${checkCell(r.PHM1, r.PHM1NAME || 'HM 1')}
        ${checkCell(r.PHM2, r.PHM2NAME || 'HM 2')}
        ${checkCell(r.HM, r.HMNAME || 'HM')}
        ${checkCell(r.TRI, r.TRINAME, true)}
        ${checkCell(r.EXT, r.EXTNAME)}
        <td class="score-col">${sc ? sc.score.toLocaleString() : '—'}</td>
      </tr>`;
    });
  } else if (tab === '4 Man Trifectas') {
    html += '<th>Tag</th><th>Dungeon / Arena</th><th>Vet</th><th>HM</th><th>Speed</th><th>No Death</th><th>Challenger</th><th>Trifecta</th></tr></thead><tbody>';
    const triDungeons = rows.filter(r => r.TYPE === 'triDungeon');
    const brpRow = rows.filter(r => r.ABBV === 'BRP');
    [...triDungeons, ...brpRow].forEach(r => {
      html += `<tr>
        <td class="abbv">${r.ABBV}</td>
        <td class="name">${r.NAME}</td>
        ${checkCell(r.VET, 'Vet')}
        ${checkCell(r.HM, 'HM')}
        ${checkCell(r.SR, 'Speed')}
        ${checkCell(r.ND, 'ND')}
        ${checkCell(r.CHA, 'Challenger')}
        ${checkCell(r.TRI, r.TRINAME, true)}
      </tr>`;
    });
  } else if (tab === 'All Scores and Tris') {
    const leftRows = rows.filter(r => ['trial', 'arena', 'endless'].includes(r.TYPE));
    const rightRows = rows.filter(r => r.TYPE === 'triDungeon');

    const buildLeftRows = (list, sectionTitle) => {
      let out = `<tr><th colspan="4" style="color:#e6c677;padding-top:8px;">${sectionTitle}</th></tr>`;
      list.forEach(r => {
        const sc = data.topScores[r.ABBV];
        const scoreText = sc ? sc.score.toLocaleString() : '—';
        out += `<tr>
          <td class="abbv">${r.ABBV}</td>
          <td class="name" style="width:155px">${r.NAME}</td>
          <td class="score-col" style="padding-right:10px">${scoreText}</td>
          ${checkCell(r.TRI, r.TRINAME, true)}
        </tr>`;
      });
      return out;
    };

    const buildRightRows = (list) => {
      let out = `<tr><th colspan="3" style="color:#e6c677;padding-top:8px;">4-Man Trifecta Dungeons</th></tr>`;
      list.forEach(r => {
        out += `<tr>
          <td class="abbv">${r.ABBV}</td>
          <td class="name" style="width:165px">${r.NAME}</td>
          ${checkCell(r.TRI, r.TRINAME, true)}
        </tr>`;
      });
      return out;
    };

    html = `
      <div style="display:flex; gap:18px; align-items:flex-start;">
        <table style="flex:1.15;">
          <thead><tr><th>Tag</th><th>Content</th><th style="text-align:right;padding-right:10px;">Score</th><th>Trifecta</th></tr></thead>
          <tbody>
            ${buildLeftRows(leftRows.filter(r => r.TYPE === 'trial'), 'Trials')}
            ${buildLeftRows(leftRows.filter(r => r.TYPE === 'arena'), 'Arenas')}
            ${buildLeftRows(leftRows.filter(r => r.TYPE === 'endless'), 'Infinite Archive')}
          </tbody>
        </table>
        <table style="flex:0.95; border-left:1px solid #3c3221; padding-left:10px;">
          <thead><tr><th>Tag</th><th>Dungeon</th><th>Trifecta</th></tr></thead>
          <tbody>
            ${buildRightRows(rightRows)}
          </tbody>
        </table>
      </div>
    `;
    document.getElementById('tableContainer').innerHTML = html;
    return;
  } else {
    const starterList = rows.filter(r => r.TYPE === 'baseDungeon-wI' || r.TYPE === 'baseDungeon-noI');
    const mid = Math.ceil(starterList.length / 2);
    const leftList = starterList.slice(0, mid);
    const rightList = starterList.slice(mid);

    const buildStarterTable = (list, hasLeftBorder = false) => {
      const borderStyle = hasLeftBorder ? 'border-left:1px solid #3c3221; padding-left:12px;' : '';
      let out = `<table style="flex:1; ${borderStyle}">
        <thead>
          <tr>
            <th style="width:44px;">Tag</th>
            <th>Dungeon</th>
            <th style="width:58px;">Vet</th>
            <th style="width:58px;">HM</th>
          </tr>
        </thead>
        <tbody>`;
      list.forEach(r => {
        out += `<tr>
          <td class="abbv" style="width:44px;">${r.ABBV}</td>
          <td class="name" style="width:auto; padding-right:10px;">${r.NAME}</td>
          ${checkCell(r.VET, 'Vet', false, 'width:58px; padding-right:4px;')}
          ${checkCell(r.HM, 'HM', false, 'width:58px; padding-left:4px;')}
        </tr>`;
      });
      out += '</tbody></table>';
      return out;
    };

    document.getElementById('tableContainer').innerHTML = `
      <div style="display:flex; gap:18px; align-items:flex-start;">
        ${buildStarterTable(leftList, false)}
        ${buildStarterTable(rightList, true)}
      </div>
    `;
    return;
  }

  html += '</tbody></table>';
  document.getElementById('tableContainer').innerHTML = html;
}

async function onSelectionChange() {
  const srv = document.getElementById('serverSelect').value;
  const acc = document.getElementById('accountSelect').value;
  const data = await pywebview.api.get_dashboard_data(srv, acc, currentState.selectedTab);
  render(data);
}

async function switchTab(tabName) {
  const data = await pywebview.api.get_dashboard_data(currentState.selectedServer, currentState.selectedAccount, tabName);
  render(data);
}

async function exportPNG() {
  try {
    await pywebview.api.export_current_png();
  } catch (err) {
    alert('Export failed: ' + err);
  }
}
const tooltipEl = document.getElementById('achTooltip');

function cleanEsoText(str) {
  if (!str) return '';
  return String(str)
    .replace(/\|c[0-9a-fA-F]{6}/g, '')
    .replace(/\|r/g, '')
    .replace(/\^[a-zA-Z]+/g, '');
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

document.addEventListener('mouseover', (e) => {
  const cell = e.target.closest('.ach-cell');
  if (!cell || !currentState) return;

  const achId = cell.dataset.achId;
  const info = currentState.details ? currentState.details[achId] : null;
  const isDone = currentState.completedIds.includes(Number(achId));

  if (!info) {
    tooltipEl.innerHTML = `
      <div class="tt-title">Achievement #${escapeHtml(achId)}</div>
      <div class="tt-desc">Log into ESO once with PithkaViewerSync enabled to load criteria details.</div>
    `;
  } else {
    let criteriaHtml = '';
    if (Array.isArray(info.criteria) && info.criteria.length > 0) {
      const items = info.criteria.map(c => {
        const cDone = c.completed >= c.required && c.required > 0;
        const progress = c.required > 1 ? ` (${c.completed}/${c.required})` : '';
        return `<li class="${cDone ? 'crit-done' : 'crit-miss'}">${cDone ? '✔' : '○'} ${escapeHtml(cleanEsoText(c.description))}${progress}</li>`;
      }).join('');
      criteriaHtml = `<ul class="tt-criteria">${items}</ul>`;
    }

    tooltipEl.innerHTML = `
      <div class="tt-title">${escapeHtml(cleanEsoText(info.name))}</div>
      <div class="tt-status ${isDone ? 'done' : 'miss'}">${isDone ? '✔ Completed' : '✘ Incomplete'}</div>
      <div class="tt-desc">${escapeHtml(cleanEsoText(info.description))}</div>
      ${criteriaHtml}
    `;
  }

  tooltipEl.style.display = 'block';
});

document.addEventListener('mousemove', (e) => {
  if (tooltipEl.style.display !== 'block') return;
  const pad = 14;
  const rect = tooltipEl.getBoundingClientRect();
  let left = e.clientX + pad;
  let top = e.clientY + pad;

  if (left + rect.width > window.innerWidth - 8) {
    left = e.clientX - rect.width - pad;
  }
  if (top + rect.height > window.innerHeight - 8) {
    top = e.clientY - rect.height - pad;
  }
  tooltipEl.style.left = Math.max(8, left) + 'px';
  tooltipEl.style.top = Math.max(8, top) + 'px';
});

document.addEventListener('mouseout', (e) => {
  if (e.target.closest('.ach-cell')) {
    tooltipEl.style.display = 'none';
  }
});

window.addEventListener('pywebviewready', async () => {
  const data = await pywebview.api.get_dashboard_data(null, null, null);
  render(data);
});
</script>
</body>
</html>
"""


# ---------------- Auto-Refresh File Watcher & Window Lifecycle ----------------
def start_file_watcher(api: ViewerAPI):
    last_mtimes = {}

    def watch_loop():
        while True:
            time.sleep(1.5)
            changed = False
            for path in (api.pithka_lua, api.sync_lua):
                if os.path.exists(path):
                    mtime = os.path.getmtime(path)
                    if last_mtimes.get(path) != mtime:
                        if path in last_mtimes:
                            changed = True
                        last_mtimes[path] = mtime
            if changed and api._window:
                time.sleep(0.25)  # wait for ESO to finish flushing file
                try:
                    data = api.get_dashboard_data()
                    api._window.evaluate_js(f"render({json.dumps(data)})")
                except Exception:
                    pass

    t = threading.Thread(target=watch_loop, daemon=True)
    t.start()


def main():
  sv_dir = find_saved_variables_dir()
  if not sv_dir:
    return

  api = ViewerAPI(sv_dir)
  threading.Thread(target=api.get_dashboard_data, daemon=True).start()

  win_cfg = api.config.get("window", {})
  x = win_cfg.get("x", 160)
  y = win_cfg.get("y", 100)
  w = max(900, win_cfg.get("width", 1160))
  h = max(600, win_cfg.get("height", 760))

  # Verify the saved position is visible on at least one connected monitor
  screens = webview.screens
  if screens:
    on_screen = any(
        s.x <= x + 50 and x < s.x + s.width and s.y <= y + 50 and y < s.y + s.height
        for s in screens
    )
    if not on_screen:
      x, y = 160, 100

  window = webview.create_window(
      get_window_title(),
      html=HTML_UI,
      js_api=api,
      x=x,
      y=y,
      width=w,
      height=h,
      background_color="#08080a",
  )
  api._window = window

  def on_moved(x, y):
    # Ignore Windows minimized coordinates (-32000)
    if x > -10000 and y > -10000:
      api.config.setdefault("window", {})["x"] = x
      api.config["window"]["y"] = y

  def on_resized(width, height):
    if width > 0 and height > 0:
      api.config.setdefault("window", {})["width"] = width
      api.config["window"]["height"] = height

  def on_closing():
    api.save_config()

  window.events.moved += on_moved
  window.events.resized += on_resized
  window.events.closing += on_closing
  start_file_watcher(api)

  icon_file = resource_path("app_icon.ico")
  if os.path.exists(icon_file):
    webview.start(icon=icon_file)
  else:
    webview.start()


if __name__ == "__main__":
    main()
