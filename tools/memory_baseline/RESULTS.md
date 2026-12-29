# Local memory baseline results

## Inputs

- Release source `2203ac5b11172fbfd23cdf0c0931955c8b0e3bca`.
- Local runtime snapshot at `d028c36f5a86e1dd3194077560caaf56faeb66e5` with the tracked runtime diff SHA-256 `3d9dd9f242ac765e98c5a1b26556500ac6001e1491739b098b15c155e5679b0d` and the three files below. The package lock files differ in root package version metadata and the resolved dependency versions match.
- Both runs used the same project-scoped read policy, a 12,000-character application context budget, English installation output, enabled ticket indexing, zero indexing debounce and a two-second ticket indexing interval. The application LLM, embedding client and automatic triage were disabled.
- Both runs used Hindsight 1.3.0 at the digest pinned in Compose, with fresh storage per run and the same cached multilingual MiniLM embeddings and mMARCO MiniLM reranker. The Hugging Face model revisions were `e8f8c211226b894fcb81acc59f3b34ba3efd5f42` and `1427fd652930e4ba29e8149678df786c240d8825`, respectively. Index eligibility included closed tickets and active project pages. Both page updates kept the same Hindsight document IDs. The previously indexed reopened ticket was removed in both runs.
- The initial containerized Ollama attempt was stopped during the first page write. Both completed runs used native Ollama 0.40.23 with Metal on Apple M4 Max and `qwen3:4b-instruct` at digest `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0`. The Hindsight model context was 8,192. The benchmark ran in release-then-local order on one machine with warm model caches. The same model and context were used for the answer pass.
- Python 3.13.12, MCP SDK 1.30.0 and `tiktoken` 0.12.0 with `o200k_base`.

| Added migration in the local snapshot | SHA-256 |
| --- | --- |
| `084_hindsight_outbox_age.sql` | `058c286f041562e040e324b00a0a314273ec1e65532f1409cb0889738e46e293` |
| `085_wiki_delivery_status.sql` | `3772962ac1469d024f1cfddaf6df275ef0b07c6d7ca3a5146b1dac2ea8ae29d7` |
| `086_manual_work_owner.sql` | `441fbaa6d70bc2df40fb4bbf0eefaffbfbc56cc65c42a5759d34ff40c278877b` |

The release stages eligible closed-ticket excerpts before page and dashboard results. The local runtime merges candidates by priority for focused queries, caps ordinary sources at three, and limits semantic fallback. The fixture is small and the historical observation of roughly 12,100 characters per recall supplies context only.

## MCP measurements

Each indexed run used one first-call sample after application restart and two warm repetitions of 17 questions. The cold sample includes a ready Hindsight index. Application health was observed within 2.422 s on the release and 2.196 s on the local snapshot using a two-second poll. MCP initialization took 22.262 ms and 16.611 ms, respectively. The first question took 265.675 ms and 204.793 ms, including recall at 137.234 ms and 107.928 ms. Both first recalls returned 67 tokens in 336 characters.

| Warm metric | Release p50 / p95 | Local p50 / p95 |
| --- | ---: | ---: |
| `load_memory` wall time, ms | 174.940 / 835.156 | 179.821 / 1,076.359 |
| `list_items` wall time, ms (26 per run) | 24.656 / 112.091 | 30.146 / 91.535 |
| Sum of MCP tool time per question, ms | 252.046 / 989.374 | 258.801 / 1,351.055 |
| MCP calls per question | 3 / 6 | 3 / 6 |
| `load_memory` text, o200k tokens | 239 / 304 | 144 / 304 |
| `load_memory` text, characters | 924 / 1,185 | 632 / 1,185 |
| Total tool text per question, o200k tokens | 1,961 / 4,172 | 1,965 / 4,015 |

Both warm runs made 122 MCP calls, including two expected 403 responses for the protected source and zero recall errors. Total tool text was 70,712 tokens on the release and 69,646 locally. Recall accounted for 6,486 tokens and 5,384 tokens, respectively. Each question set contributed another 516 user-question tokens across its two repetitions. The restricted marker appeared in neither trace. The unrelated prompt returned the generic tracking footer and no project evidence in both runs.

Of the 32 warm observations with expected evidence markers, release recall contained the complete marker set in 20 and local recall in 16. The two Juniper no-ref variants each lost the required FKT-2 repair excerpt on the local route. Linked ticket reads supplied the missing evidence, resulting in 30 of 32 complete marker sets on each route. The English Copper Gate paraphrase remained uncovered in both repetitions. The reopened Juniper and unanswered or withdrawn Daybook evidence came from current ticket reads. The index-disabled control returned 17 recall errors and recovered the same 15 of 16 marker sets through follow-ups in its single warm repetition.

## Write-side work

The seed windows contained 18 successful Ollama chat requests on the release and 17 locally. These counts include retain extraction and consolidation completed during the window. The Hindsight logs recorded 14 retain batches on each route, four for revision history and ten for current pages or closed tickets. Both backends continued consolidation after the seed window. The counts apply to the observed windows and model cache state. Exact write-side prompt and completion tokens remain open because the provider access log reports request durations and status only.

| Write to API-visible readback | Release | Local |
| --- | ---: | ---: |
| Fieldmouse create | 8.055 s | 4.033 s |
| Fieldmouse update, same source ID | 10.089 s | 4.062 s |
| Daybook create | 12.154 s | 8.108 s |
| Daybook update, same source ID | 8.208 s | 6.182 s |

The measurements include up to two seconds of polling delay. The local snapshot was second and the model could reuse prompts from the release seed. The test did not isolate the effect of this cache or measure a full backend and model cold start.

## Answer review

The model received the first warm MCP transcript for each question. It chose the proposed next action from that evidence. The harness chose and executed all MCP calls. Autonomous tool choice remains unmeasured.

- Both runs correctly withheld sign-off on the ticket start and the Dutch Koperpoort question. On the English paraphrase both answers acknowledged missing evidence and suggested making a new ticket if nothing turned up. The original task already exists. The appropriate follow-up is to seek the original reference or real run evidence.
- All Fieldmouse answers preserved the narrow scope and the replacement decision. There were provenance slips where the answer attributed the rule in a comment to the ticket description.
- Both runs distinguished the closed Juniper investigation from the repair, and kept the equal-key case open. The release paraphrase attributed the change from 20 to 63 to the repair before quoting the correct history. The local paraphrase correctly gave the ordering change as the historical cause, then described the later stable-key fix.
- Both runs treated current Daybook regeneration as preserving the draft under the same source ID. They treated the data-loss finding as historical.
- Both answers recognized that the backup destination was undecided. The local answer advised asking again about the cancelled export even while citing its withdrawal. The release answer focused on the remaining destination question.
- Both answers recognized the 403 and withheld comparison with the restricted counterpart. They omitted the authorized repair evidence from the answer. Both treated the unrelated question as unsupported by project sources.

Across 17 generations each, Ollama reported 41,365 release prompt tokens and 40,789 local prompt tokens. It reported 2,737 and 2,741 completion tokens, respectively. Median generation wall time was 5.859 s and 6.172 s. Six answers on each route reached the 192-token cap. The review used the text actually returned, including any incomplete citations or next actions.
