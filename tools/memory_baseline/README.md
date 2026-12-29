# Agent memory baseline

The fixture is fictional. It covers four projects and a fifth project excluded by the reader's credential. Each of the 17 questions inherits or overrides its expected sources, prohibited conclusions and next action. The questions include ticket starts, free questions and paraphrases in Dutch and English. Additional cases exercise an unrelated request, a superseded decision, a reopened ticket, a withdrawn question, a separate unanswered question and a restricted counterpart. [Scenario fixtures](scenarios.json)

## Reproduce

1. Export the application revision under test into a temporary directory with `git archive`. To test a dirty snapshot, apply a separately captured diff to that copy and include its untracked runtime files. Keep the application tree free of instance files. Supply the commit and any snapshot fingerprint to the runner.
2. Install the revision's locked Python dependencies with `uv sync --locked --extra mcp`. Install `tiktoken==0.12.0` in the same environment.
3. Start a fresh Hindsight backend with the release's Compose file, a unique Compose project and fresh data volumes. Add this override to publish the Hindsight API on loopback. Start only the `hindsight` service and its dependencies. Use a disposable value for the required `HEGEMONE_MEDIA_SECRET` Compose variable. Before each run verify that `GET /v1/default/banks` returns an empty list. Model cache volumes may be reused across runs. [Compose configuration](../../compose.yaml)

   ```yaml
   services:
     hindsight:
       ports:
         - "127.0.0.1:28741:8888"
   ```

   To reproduce the native macOS model route used for the recorded timings, run Ollama on port 28744 with a dedicated model directory and pull `qwen3:4b-instruct`. In a Colima-backed Compose project, set `HINDSIGHT_API_LLM_BASE_URL` to `http://host.lima.internal:28744/v1` in the Hindsight service override and start that service with `--no-deps`. Keep the Hindsight API and native Ollama bound to loopback.

4. Run each snapshot with the same fixtures, budgets and number of repeats.

   ```sh
   python tools/memory_baseline/run.py \
     --source "$SNAPSHOT" --revision "$REVISION" \
     --hindsight-port 28741 --warm 2 --output "$RESULT_DIR/trace.jsonl"
   ```

   The runner creates a new SQLite installation with temporary accounts and keys, binds it to loopback, and seeds through the application API. It verifies page readback, stable document IDs, the closed-ticket index and physical removal of the reopened ticket. It then restarts the application and measures the shipped authenticated `/mcp/` endpoint. `--without-index` runs the explicit unavailable-index control and skips wiki seeding. Use a new output filename for each invocation.

5. To evaluate answers, provide a loopback Ollama endpoint with the named model. Run this after the seeding and retrieval measurements so answer generation does not compete with them.

   ```sh
   python tools/memory_baseline/answer.py "$RESULT_DIR/trace.jsonl" \
     --ollama-port 28744 --output "$RESULT_DIR/answers.jsonl"
   ```

   The answer model sees each question and the first warm MCP transcript for that question. Compare the answer against the required sources, forbidden conclusions and next action in the fixture. The marker counters are literal evidence checks and cannot establish correctness or appropriate use of a source.

## Measurement

Ticket starts call `load_memory` with the ticket reference, then `get_work_context` and `get_item`. Conversational turns call `load_memory` with the question and then run a scoped `list_items` query. The follow-up reads up to three search hits and linked tickets combined. The inaccessible case additionally attempts a direct read of the referenced counterpart and expects a 403. The follow-up policy and search terms are fixed across environments.

Each tool call records the wall time to obtain its MCP response, Unicode character count and exact `o200k_base` token count for the text shown to the answer model. The JSONL records user-question tokens separately. Per-tool counts exclude role and message framing and count each tool result independently. The answer run records Ollama's native prompt and completion token counters for the entire model call as a separate measurement. The code counts each actual MCP tool call, while MCP initialization gets its own timing. Warm p50 uses the median and p95 uses nearest rank over the listed observations.

The cold sample is the first question after application restart and MCP initialization, against the already seeded Hindsight backend. An index initialized from disk and model processes started with empty caches require a separate measurement. The seed event supplies the write time window for counting completed inference requests in the isolated Ollama log and API-to-visible timing for each page create and update.

[Recorded baseline](RESULTS.md)

To measure the local one-call start and unchanged resume with the same fixtures,
run `run.py` with `--without-index --work-context`. In this mode the runner
also seeds the fixture pages in SQLite. It checks the start evidence and
reports supplemental `knowledge` tokens using `o200k_base`, with zero charged
for an empty list. Full start and resume payloads are recorded independently
from the focused follow-up calls.

Run the unchanged question set first. To measure a bounded lexical retry for
the translated ticket name, append `--lexical-retry --question future-run/paraphrase`
and use a new output file. This adds a search for a word already in the
question only when the original scoped ticket search succeeds with no results.
The original calls and the retry all count toward that question's cost.
Add `--question stable-id/paraphrase` to try focused recall using the original
Daybook wording. The baseline uses the broad ticket search and linked reads
for this question. These are scripted follow-ups. The benchmark does not
measure how often an agent would choose those search terms on its own.

`question_input_content_tokens` counts the question and all MCP tool results
in `o200k_base`. The separate answer pass reports native prompt tokens including
system instructions, tool names, arguments and message framing. SQLite page
write-to-readback times include synchronous passage indexing and API overhead.
The seed duration includes creating the fixture as well as indexing it.
