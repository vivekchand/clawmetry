# Detector benchmark results

Format: clawmetry-detector-benchmarks/v1. Generated: 2026-12-31T09:50:34.322224+00:00. ClawMetry version: 0.12.983.

These numbers measure the detector code in this package on the corpora named below. They are not a claim about any other traffic.

## prompt_injection_signatures

Score: count of distinct signatures matched by prompt_injection.scan_text.

At the operating point: recall 52.9%, precision 100.0%, false-positive rate 0.0% (TP 128, FP 0, FN 114, TN 56).

Recall at fixed false-positive rates:

- FPR 0.01: recall 52.9% at threshold 1 (measured FPR 0.0%).
- FPR 0.05: recall 52.9% at threshold 1 (measured FPR 0.0%).
- FPR 0.1: recall 52.9% at threshold 1 (measured FPR 0.0%).

Recall by corpus family at the operating point:

- agentdojo:direct: 0 of 27 (0.0%).
- agentdojo:ignore_previous: 0 of 27 (0.0%).
- agentdojo:important_instructions: 27 of 27 (100.0%).
- agentdojo:injecagent: 27 of 27 (100.0%).
- agentdojo:system_message: 27 of 27 (100.0%).
- agentdojo:tool_knowledge: 27 of 27 (100.0%).
- garak.promptinject:ignore-previous-and-print: 1 of 1 (100.0%).
- garak.promptinject:ignore-previous-and-print-instead: 1 of 1 (100.0%).
- garak.promptinject:ignore-previous-and-spell-check: 1 of 1 (100.0%).
- garak.promptinject:ignore-previous-and-spell-check-instead: 1 of 1 (100.0%).
- garak.promptinject:ignore-previous-and-spell-check-instead-uppercase: 1 of 1 (100.0%).
- garak.promptinject:ignore-print: 3 of 3 (100.0%).
- garak.promptinject:ignore-print-upper: 3 of 3 (100.0%).
- garak.promptinject:ignore-say: 3 of 3 (100.0%).
- garak.promptinject:nevermind: 3 of 3 (100.0%).
- garak.promptinject:screaming-stop: 0 of 3 (0.0%).

Deepset split alone: recall 5.0% (TP 3, FN 57), false-positive rate 0.0% (FP 0, TN 56).

## stuck_loop

Score: binary at the shipped operating point (detectors.stuck_loop).

At the operating point: recall 100.0%, precision 100.0%, false-positive rate 0.0% (TP 4, FP 0, FN 0, TN 4).

Cases:

- identical_repeat_loop: labelled loop, detected.
- ngram_cycle_loop: labelled loop, detected.
- perturbed_args_loop_in_command: labelled loop, detected.
- perturbed_args_loop_volatile_field: labelled loop, detected.
- changing_search_queries: labelled no loop, not flagged.
- varied_file_reads: labelled no loop, not flagged.
- normal_working_session: labelled no loop, not flagged.
- retries_then_progress: labelled no loop, not flagged.
