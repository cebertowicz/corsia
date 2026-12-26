"""Read one audit tool's JSON report for security-audit.sh.

Usage: security_audit_report.py pip|npm, with the tool's output on stdin.

Prints the number of findings on the first line and the readable report after it.
Exits 1 when the input isn't that tool's report. The tools' own exit codes can't
say so: both exit 1 for findings and for an audit that could not run.
"""

from __future__ import annotations

import json
import sys
from typing import Any


def _pip_report(report: dict[str, Any]) -> tuple[int, list[str]]:
    findings = 0
    lines = []
    for package in report["dependencies"]:
        if "skip_reason" in package:
            lines.append(f"{package['name']}: not checked. {package['skip_reason']}")
            continue
        for vuln in package["vulns"]:
            findings += 1
            aliases = f" ({', '.join(vuln['aliases'])})" if vuln["aliases"] else ""
            fixed = f"fixed in {', '.join(vuln['fix_versions'])}" if vuln["fix_versions"] else "no fixed version listed"
            lines.append(f"{package['name']} {package['version']}: {vuln['id']}{aliases}, {fixed}")
    lines.append(f"{len(report['dependencies'])} packages read, {findings} known vulnerabilities")
    return findings, lines


def _npm_report(report: dict[str, Any]) -> tuple[int, list[str]]:
    """Count the packages with an advisory of their own, not those that only depend on one."""
    if "auditReportVersion" not in report:
        raise ValueError("no auditReportVersion")
    findings = 0
    lines = []
    for name, package in report["vulnerabilities"].items():
        advisories = [via for via in package["via"] if isinstance(via, dict)]
        if advisories:
            findings += 1
            lines.append(f"{name} {package['range']}: {package['severity']}")
            lines.extend(f"  {advisory['title']} - {advisory['url']}" for advisory in advisories)
        else:
            lines.append(f"{name} {package['range']}: depends on a vulnerable {', '.join(package['via'])}")
    lines.append(f"{findings} packages with known vulnerabilities")
    return findings, lines


def main() -> int:
    read = {"pip": _pip_report, "npm": _npm_report}[sys.argv[1]]
    try:
        findings, lines = read(json.load(sys.stdin))
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"The {sys.argv[1]} audit gave no report ({type(error).__name__}: {error})", file=sys.stderr)
        return 1
    print(findings, *lines, sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
