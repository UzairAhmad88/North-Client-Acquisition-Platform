"""Turn a JUnit report into counts and grouped failures (CI annotations and summary)."""

import collections
import os
import sys
import xml.etree.ElementTree as ET

label, path = sys.argv[1], sys.argv[2]
if not os.path.exists(path):
    print(f"::error title={label}::no test report was produced")
    sys.exit(0)

counts = collections.Counter()
groups = collections.defaultdict(list)
for case in ET.parse(path).getroot().iter("testcase"):
    name = f"{case.get('classname', '')}::{case.get('name')}"
    problem = case.find("failure")
    if problem is None:
        problem = case.find("error")
    skipped = case.find("skipped")
    if problem is not None:
        counts["failed"] += 1
        message = (problem.get("message") or "").strip().splitlines()
        groups[(message[0] if message else "no message")[:220]].append(name)
    elif skipped is not None:
        counts["expected failure" if "xfail" in (skipped.get("type") or "") else "skipped"] += 1
    else:
        counts["passed"] += 1

totals = ", ".join(
    f"{counts[key]} {key}" for key in ("passed", "failed", "skipped", "expected failure")
)
ordered = sorted(groups.items(), key=lambda item: -len(item[1]))
print(f"::notice title={label}::{totals}")
for message, names in ordered[:8]:
    text = f"{len(names)}x {message} | first: {names[0]}".replace("%", "%25")
    print(f"::error title={label}::{text}")

with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as out:
    out.write(f"## {label}\n\n{totals}\n\n")
    for message, names in ordered:
        out.write(f"<details><summary>{len(names)} x <code>{message}</code></summary>\n\n")
        out.writelines(f"- {name}\n" for name in names)
        out.write("\n</details>\n\n")
