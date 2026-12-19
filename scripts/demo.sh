#!/usr/bin/env bash
# Walk through Architekt from the command line with the shipped samples. Safe to re-run:
# everything goes into a fresh temporary folder. Nothing is deployed and nothing leaves the machine.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d -t architekt-walkthrough-XXXXXX)"
step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

step "1. The built-in first slice (template -> validate -> fix -> export -> report)"
architekt demo --data "$OUT/demo-data" --out "$OUT/demo-export"

step "2. A design with problems: four findings, two of them block export"
architekt validate samples/designs/needs-review.design.json || echo "(exit $? as expected: blockers found)"

step "3. Lose each zone, region and shared component in turn"
architekt sweep samples/designs/conceptual-redundant-service.design.json || true

step "4. Next free /24 inside the three-tier VPC"
architekt netplan samples/designs/aws-three-tier.design.json --network shop-vpc --prefix 24 || true

step "5. Cost at peak usage (illustrative rates; unpriced lines keep it INCOMPLETE)"
architekt cost samples/designs/conceptual-redundant-service.design.json --assumptions samples/usage/checkout-peak.json || true

step "6. Steady month vs peak, line by line"
architekt cost-compare samples/designs/conceptual-redundant-service.design.json \
  samples/designs/conceptual-redundant-service.design.json --assumptions samples/usage/checkout-month.json

step "7. What changed between the clean and the needs-review design"
architekt diff samples/designs/aws-three-tier.design.json samples/designs/needs-review.design.json

step "8. A verifiable report bundle (HTML, Markdown, SVG, design, validation, manifest)"
architekt report samples/designs/aws-three-tier.design.json --out "$OUT/report" --title "Three-tier sample"
architekt verify-bundle "$OUT/report/report-bundle.zip" | head -5

step "9. Seed a studio data folder and check it"
architekt seed --data "$OUT/studio"
architekt doctor --data "$OUT/studio"

printf '\nEverything is in %s\nStart the studio with: architekt serve --data %s/studio\n' "$OUT" "$OUT"
