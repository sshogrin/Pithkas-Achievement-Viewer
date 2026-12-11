import os
import pprint
from PithkaViewer import find_saved_variables_dir, parse_lua_assignment

sv_dir = find_saved_variables_dir()
sync_lua = os.path.join(sv_dir, "PithkaViewerSync.lua")
print("Reading:", sync_lua)

sync_vars = parse_lua_assignment(sync_lua, "PithkaViewerSyncVars")
details = sync_vars.get("globalDetails", {})

if not details:
    raise RuntimeError(f"globalDetails is empty! Keys found in sync_vars: {list(sync_vars.keys())}")

out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "achievements_static.py")
with open(out_path, "w", encoding="utf-8") as f:
    f.write("STATIC_ACHIEVEMENTS = ")
    f.write(pprint.pformat(details, width=120, sort_dicts=True))
    f.write("\n")

print(f"SUCCESS: Exported {len(details)} achievements to {out_path}")
