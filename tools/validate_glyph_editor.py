import json
import pathlib
import re
import sys

source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(r"const PY_CODE=(.*?);\\nlet promise=", source, re.S)
if not match:
    raise SystemExit("Could not locate embedded Python engine")
python_source = json.loads(match.group(1))
compile(python_source, "glyph-editor-engine.py", "exec")
script_match = re.search(r"<script>(.*?)</script>", source, re.S)
if not script_match:
    raise SystemExit("Could not locate glyph editor JavaScript")
pathlib.Path(sys.argv[2]).write_text(script_match.group(1), encoding="utf-8")
print("Embedded Python syntax: OK")
print("JavaScript extracted for node --check")
