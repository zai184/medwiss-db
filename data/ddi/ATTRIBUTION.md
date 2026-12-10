# Interaction dataset — attribution

## DDInter 2.0

Drug–drug interaction data: **DDInter 2.0**, Computational Biology & Drug
Design Group, Central South University.

- Source: https://ddinter2.scbdd.com/ (14 ATC-class CSV files, downloaded by
  `scripts/ddi.py build`)
- Citation: DDInter 2.0 — an online drug–drug interaction database and
  interaction checker (Nucleic Acids Research).
- License: **CC BY-NC-SA 4.0** — attribution required, non-commercial use only,
  share-alike. The derived SQLite file (`data/ddi/interactions.sqlite`) is a
  derivative and inherits the same license; it is not distributed in the
  repository.

## Austrian brand aliases

Brand name → substance → ATC mapping is derived from the **BASG
Arzneispezialitätenregister** (Medikamente Info Austria,
https://medikamente.basg.gv.at), the public Austrian medicinal-products
register maintained by the Bundesamt für Sicherheit im Gesundheitswesen.

## Disclaimer

DDInter is incomplete; absence of an interaction does not mean the combination
is safe, and the `Unknown` severity level is not an assessment. This tool is
not a medical device and does not replace the Fachinformation (SmPC) or a
pharmacist's review.
