"""Draw the cost and reliability frontier of the recorded run as docs/frontier.svg."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STYLE = {  # color and marker per autoscaler, as on the dashboard
    "nakhoda": ("Nakhoda", "#32127A", "circle"),
    "hpa": ("HPA", "#00A693", "square"),
    "fasthpa": ("FastHPA", "#870074", "triangle"),
    "predictive": ("PredictiveHPA", "#D99058", "down"),
}
W, H = 560, 360
LEFT, RIGHT, TOP, BOTTOM = 64, 24, 20, 300
X_MIN, Y_MAX, LIMIT = 40, 10, 5


def x(cost):
    return LEFT + (100 - max(X_MIN, cost)) / (100 - X_MIN) * (W - LEFT - RIGHT)


def y(violations):
    return TOP + min(Y_MAX, violations) / Y_MAX * (BOTTOM - TOP)


def marker(kind, cx, cy, color, r=7):
    if kind == "circle":
        return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{color}"/>'
    if kind == "square":
        return f'<rect x="{cx - r:.1f}" y="{cy - r:.1f}" width="{2 * r}" height="{2 * r}" fill="{color}"/>'
    sign = 1 if kind == "triangle" else -1
    points = [(cx, cy - sign * r * 1.2), (cx + r, cy + sign * r * 0.8), (cx - r, cy + sign * r * 0.8)]
    return f'<polygon points="{" ".join(f"{px:.1f},{py:.1f}" for px, py in points)}" fill="{color}"/>'


def arrow(x0, y0, x1, y1):
    return (f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" stroke="#1a1a1a" stroke-width="1.6" '
            f'marker-end="url(#head)"/>')


def main():
    recording = json.loads((ROOT / "web" / "recording.json").read_text())
    totals = {key: lane["totals"] for key, lane in recording["lanes"].items()}
    costliest = max(entry["pod_seconds"] for entry in totals.values())
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
             'font-family="Helvetica, Arial, sans-serif" font-size="13">',
             '<defs><marker id="head" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">'
             '<path d="M0,0 L8,4 L0,8 z" fill="#1a1a1a"/></marker></defs>',
             f'<rect width="{W}" height="{H}" fill="#ffffff"/>']
    for cost in range(100, X_MIN - 1, -10):
        parts.append(f'<line x1="{x(cost):.1f}" y1="{TOP}" x2="{x(cost):.1f}" y2="{BOTTOM}" stroke="#F2F2F2"/>')
        parts.append(f'<text x="{x(cost):.1f}" y="{BOTTOM + 18}" text-anchor="middle" fill="#4A4A4A">{cost}</text>')
    for violations in range(0, Y_MAX + 1, 5):
        parts.append(f'<line x1="{LEFT}" y1="{y(violations):.1f}" x2="{W - RIGHT}" y2="{y(violations):.1f}" stroke="#F2F2F2"/>')
        parts.append(f'<text x="{LEFT - 8}" y="{y(violations) + 4:.1f}" text-anchor="end" fill="#4A4A4A">{violations}</text>')
    parts.append(f'<line x1="{LEFT}" y1="{y(LIMIT):.1f}" x2="{W - RIGHT}" y2="{y(LIMIT):.1f}" stroke="#CC3333" '
                 'stroke-width="1.4" stroke-dasharray="5 4"/>')
    parts.append(f'<text x="{W - RIGHT - 4}" y="{y(LIMIT) + 16:.1f}" text-anchor="end" fill="#CC3333">5% limit</text>')
    parts.append(arrow(LEFT, BOTTOM, W - RIGHT, BOTTOM))
    parts.append(arrow(LEFT, BOTTOM, LEFT, TOP - 8))
    parts.append(f'<text x="{(LEFT + W - RIGHT) / 2}" y="{H - 14}" text-anchor="middle" fill="#1a1a1a">'
                 'cost, % of the costliest</text>')
    parts.append(f'<text transform="translate(18 {(TOP + BOTTOM) / 2}) rotate(-90)" text-anchor="middle" '
                 'fill="#1a1a1a">SLO violations, %</text>')
    # Better toward the upper right, one arrow per axis from the empty lower left.
    tx, ty = LEFT + 24, BOTTOM - 22
    parts.append(arrow(tx, ty, tx + 40, ty))
    parts.append(arrow(tx, ty, tx, ty - 40))
    parts.append(f'<text x="{tx + 46}" y="{ty + 4}" font-weight="600">cheaper</text>')
    parts.append(f'<text x="{tx - 4}" y="{ty - 48}" font-weight="600">fewer violations</text>')
    for key, (name, color, kind) in STYLE.items():
        if key not in totals:
            continue
        cx, cy = x(100 * totals[key]["pod_seconds"] / costliest), y(totals[key]["violation_rate"])
        parts.append(marker(kind, cx, cy, color))
        anchor, dx = ("end", -12) if cx > W - RIGHT - 90 else ("start", 12)
        parts.append(f'<text x="{cx + dx:.1f}" y="{cy + 18:.1f}" text-anchor="{anchor}" fill="{color}" '
                     f'font-weight="700">{name}</text>')
    parts.append("</svg>")
    (ROOT / "docs" / "frontier.svg").write_text("\n".join(parts) + "\n")


if __name__ == "__main__":
    main()
