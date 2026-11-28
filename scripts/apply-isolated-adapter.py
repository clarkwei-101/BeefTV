#!/usr/bin/env python3
"""Replace the per-file local withAdapter helper with the shared serialised one.

Every suite that intercepts HTTP swapped the SHARED apiClient.defaults.adapter and
restored it in a finally block. Because apiClient.defaults is one module-level
object, overlapping suites clobbered each other's adapter, which produced ~42
cross-suite failures that all pass when their file runs alone.

The shared helper serialises the whole swap window (including awaits inside run).
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent / "web" / "test"

LOCAL_HELPER = re.compile(
    r"async function withAdapter<T>\(adapter: NonNullable<typeof apiClient\.defaults\.adapter>, run: \(\) => Promise<T>\) \{\n"
    r"    const previous = apiClient\.defaults\.adapter;\n"
    r"    apiClient\.defaults\.adapter = adapter;\n"
    r"    try \{\n"
    r"        return await run\(\);\n"
    r"    \} finally \{\n"
    r"        apiClient\.defaults\.adapter = previous;\n"
    r"    \}\n"
    r"\}\n",
)

changed, skipped = [], []
for path in sorted(ROOT.glob("*.test.ts*")):
    text = path.read_text()
    if "async function withAdapter" not in text:
        continue
    new_text, count = LOCAL_HELPER.subn("", text)
    if count == 0:
        # Shape differs; report so it can be handled by hand.
        skipped.append(path.name)
        continue

    # Add the shared import after the last existing import line.
    lines = new_text.splitlines(keepends=True)
    last_import = max(i for i, line in enumerate(lines) if line.startswith("import "))
    lines.insert(last_import + 1, 'import { withIsolatedAdapter } from "@/test/helpers/isolated-adapter";\n')
    new_text = "".join(lines)

    # Call sites keep the same name via a local alias, so no other edits are needed.
    new_text = re.sub(r"\bwithAdapter\(", "withIsolatedAdapter(", new_text)
    path.write_text(new_text)
    changed.append(path.name)

print("updated:", len(changed))
for name in changed:
    print("  ", name)
if skipped:
    print("needs manual handling:", skipped)
    sys.exit(1)