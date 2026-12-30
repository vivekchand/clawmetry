# Cost and token sources (REQ-OBS-CEA-025)

## Requirement

Operators use Usage and Sessions to check spend. The published rate label can describe both a reported cost and a local calculation.
An operator needs to know which figures the runtime supplied before investigating a difference with a bill.

Show Official for reported figures, including zero. Show Estimated for local prices and allocations.
Show Mixed with counts when both sources contribute. Leave figures without evidence unlabeled.
Keep the financial explanation and all amounts. A reported count does not establish the source of a price.
Exclude parser health, hosted rendering and changes to rates.
A runtime name or a positive amount cannot establish the source because one runtime can supply both kinds of data.

## Blueprint

Store nullable origins on new events in clawmetry/local_store.py and session metadata in clawmetry/sync.py.
Use clawmetry/cost_origin.py to combine counts from the same rows as each total.
Extend provenance entries in usage, session, fleet and snapshot responses. Use provenance.js for display.
If some contributors lack evidence, record the gap. Suppress a single source label for incomplete totals.
Official means the runtime reported the figure. It does not confirm a charge.

A wrong label can mislead an operator during reconciliation. Test zero, missing history, allocation and mixed totals.
To roll back, remove the labels and stop writing origins. Leave the nullable columns in place.
