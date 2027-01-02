# LightRAG consultation service (F-11)

FastAPI service that answers jewelry consultation questions from **approved (ACTIVE) knowledge
documents** with [LightRAG](https://github.com/HKUDS/LightRAG) `lightrag-hku==1.5.8`. Only the
Experience service calls it; it never writes MEMORA databases.

- MF01-S01 / BR20: advise only from ACTIVE knowledge; never set prices, stock, configurations,
  consent, orders or approvals. Catalog facts come from the backend (`productCandidates`).
- NFR-P-01: answers within 20 s (`QUERY_TIMEOUT_SECONDS`, default 18 s, else `504`).
- NFR-S-01: the index holds only Manager-approved documents. No fingerprint, audio, Memory, PIN
  or chat history is indexed. Questions, answers and document text are never logged.

## How the index stays ACTIVE-only

Experience owns `platform.lightrag_knowledge_documents`. When a Manager activates a document,
Experience (BullMQ job) calls `POST /v1/documents/index` with `docId = lightrag_doc_id`. On
deactivation or when a newer version supersedes it, Experience calls
`DELETE /v1/documents/{docId}`. So the index is exactly the set of ACTIVE documents.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness, `index` (storages initialized), `storage`, storage names. No secret. |
| POST | `/v1/documents/index` | Read `sourceKey` from Garage (PDF, Markdown, text), extract text, insert into LightRAG with a fixed `docId`. Idempotent (`reused: true`); a `FAILED` document is cleared and retried. |
| GET | `/v1/documents/{docId}` | Index status: `PENDING`, `PROCESSING`, `INDEXED`, `FAILED`. |
| DELETE | `/v1/documents/{docId}` | Remove a document, its chunks and graph elements. `deleted: false` if absent. |
| POST | `/v1/query` | Answer `{question, history[<=10], productCandidates[<=10], needProfile?, language, mode}` with references. |
| POST | `/v1/analyze` | Intent and need analysis of one message (D-AI-09); structured JSON only, no answer. |
| POST | `/v1/ring-design/analyze` | Ring-blank shape chat turn before Meshy: questions with options, notice topics, spec, final Meshy prompt. |

Language of the customer's text (`/v1/query`, `/v1/analyze`, `/v1/ring-design/analyze`) is decided
in code from the text itself (`app/core/language.py`: a Vietnamese letter means `vi`, otherwise
common vi/en words are counted). The request `language` is used only when the text does not tell
(then, on `/v1/analyze` without one, the model's). `/v1/query` returns the `language` it answered
in, `/v1/analyze` the decided `language`.

`/v1/*` needs header `X-Memora-Lightrag-Secret` (constant-time compare; auth is checked before
body validation). Responses use the API Gateway envelope:
success `{statusCode, message, data}`, error `{statusCode, code, message, path, timestamp}`.

| Code | HTTP | When |
|---|---|---|
| `INVALID_REQUEST` | 400 | Body or path invalid |
| `UNAUTHORIZED` | 401 | Missing or wrong secret |
| `OBJECT_NOT_FOUND` / `DOCUMENT_NOT_FOUND` | 404 | Source file missing / not in index |
| `DOCUMENT_TOO_LARGE` | 413 | Over `MAX_DOCUMENT_BYTES` (20 MB) |
| `DOCUMENT_UNREADABLE` / `DOCUMENT_EMPTY` | 422 | Cannot read / fewer than 50 characters of text |
| `INDEXING_FAILED` | 502 | LightRAG or the LLM failed while indexing |
| `INDEX_UNAVAILABLE` / `STORAGE_UNAVAILABLE` / `LLM_UNAVAILABLE` | 503 | Dependency down |
| `QUERY_TIMEOUT` | 504 | Answer slower than `QUERY_TIMEOUT_SECONDS` |
| `ANALYZE_INVALID_OUTPUT` | 502 | `/v1/analyze`: model output failed validation (one parse attempt) |
| `ANALYZE_TIMEOUT` | 504 | `/v1/analyze` slower than `ANALYZE_TIMEOUT_SECONDS` (default 5 s; measured 1.4-3.7 s on claude-haiku-5-5) |
| `RING_DESIGN_REFUSED` | 422 | `/v1/ring-design/analyze`: the model declined the description |
| `RING_DESIGN_INVALID_OUTPUT` / `RING_DESIGN_TIMEOUT` | 502 / 504 | `/v1/ring-design/analyze`: invalid output / slower than `RING_DESIGN_TIMEOUT_SECONDS` (default 10 s) |

Body validation errors are `400 INVALID_REQUEST` on every route (not FastAPI's default 422).

## `POST /v1/analyze` (intent and need analysis)

Experience calls it before `/v1/query` (plan AI-INT, D-AI-09). The model only reads the message and
returns structured JSON; Experience code decides the route. It calls the LLM directly (Claude
structured output, or `response_format` json_schema with `LLM_PROVIDER=openai`), not LightRAG.
Message text, history and answers are never logged (only intent names, flags and latency).

Request:

```json
{
  "message": "mình muốn mua nhẫn cầu hôn tầm 10 củ",
  "history": [{ "role": "user", "content": "..." }],
  "profile": { "occasion": "proposal" },
  "catalog": { "materials": ["silver_925"], "gemstones": ["cz", "ruby"], "styles": ["minimal"] },
  "language": "vi"
}
```

- `message` 1..2000 chars; `history` at most 5 `{role, content}` turns; `language` `vi|en` (optional).
- `profile` (optional): the 14 slot keys only, all optional, unknown keys rejected (see below).
- `catalog` (optional): `materials`, `gemstones`, `styles`, each at most 50 items of 1..80 chars.
  When given, `material` / `gemstone` / `style` values must come from these lists (`gemstone` may
  also be `none`); other values the customer asks for go to `unmatched`, and the service also moves
  any out-of-list value the model returns into `unmatched`. Without `catalog` (phase 1) the three
  slots are free lowercase strings.

Response `data` (`statusCode 200`, envelope as above):

```json
{
  "intents": [{ "name": "recommend_ring", "confidence": 0.93 }],
  "slots": { "occasion": "proposal", "budget_vnd": { "min": null, "max": 10000000 }, "...": null },
  "missing_slots": [],
  "clarifying_question": null,
  "flags": { "sensitive_data": false, "action_request": false, "prompt_injection": false, "complaint": false },
  "unmatched": [],
  "language": "vi",
  "latencyMs": 640,
  "model": "claude-haiku-5-5"
}
```

- `intents`: 1 or 2 of `recommend_ring`, `knowledge_question`, `price_question`,
  `after_sales_issue`, `order_status`, `claim_status`, `availability_check`, `human_handoff`,
  `greeting`, `out_of_scope`; primary first; `confidence` 0..1.
- `slots`: always all 14 keys: `occasion`, `recipient`, `budget_vnd {min,max}`, `material`,
  `gemstone`, `style`, `quantity` (1|2), `personalization`, `ring_size`, `deadline`, `topic` (20
  topics), `product_ref`, `order_ref`, `issue_type`; `null` when not applicable.
- `missing_slots` / `clarifying_question` (at most 2 questions, user's language) follow the minimum
  slots: `recommend_ring` needs `occasion` or `budget_vnd`, price needs `product_ref`,
  `after_sales_issue` needs `issue_type`.
- `flags`: `sensitive_data`, `action_request`, `prompt_injection`, `complaint`.

Errors: `401 UNAUTHORIZED`, `400 INVALID_REQUEST`, `503 LLM_UNAVAILABLE` (provider error or no
analyzer configured), `504 ANALYZE_TIMEOUT` (server cut-off `ANALYZE_TIMEOUT_SECONDS`, default 5;
the Experience client should wait about 3.5 s), `502 ANALYZE_INVALID_OUTPUT` (model output failed
Pydantic validation, e.g. confidence outside 0..1, more than 2 intents; not retried).

Settings: `ANALYZE_TIMEOUT_SECONDS` (default 5), `ANALYZE_EFFORT` (default `low` with
`LLM_PROVIDER=anthropic`; same allowed values and `xhigh`/`max` rule as `LLM_EFFORT`; not supported
with `openai`). It reuses `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL`, `LLM_THINKING`
(`off` sends `thinking: {type: disabled}`). Structured outputs accept only a subset of JSON Schema,
so ranges and item counts are enforced by Pydantic after parsing, not in the schema.

## `POST /v1/ring-design/analyze` (ring-blank shape before Meshy)

The customer describes the SHAPE of a custom ring blank in a chat; the result feeds Meshy
text-to-3D. Stateless: the caller sends `history` and the previous `spec` every turn.
Contract and decisions: `memora-backend/docs/plans/active/ring-design-prompt-analyzer.md`.

Request: `message` (1..1000, what the customer typed) and/or `answers` (options the customer picked:
`{field, value, label?}`, at most 4), `history` (at most 12 turns), `spec` (previous turn's spec,
unknown keys rejected), `language` `vi|en`. One of `message` / `answers` is required. Enum answers
(`placement`, `style`, `detailLevel`, `bandProfile`, `surface`, `bandClosure`), `count` (1..12) and
`openwork` (`true`/`false`) are checked: a bad value is `400`.

Response `data`: `status` (`NEED_INFO` | `READY` | `OUT_OF_SCOPE`), `restrictedTopics`
(`RING_SIZE`, `MATERIAL_COLOR`, `GEMSTONE`, `ENGRAVING_TEXT`), `multiMaterial`, `notice`, `questions`
(`{field, text, options: [{label, value}], allowCustom: true}`, at most 2), `reply` (text to show),
`spec`, `missingFields`, `summary` and `meshyPrompt` (READY only), `flags.promptInjection`,
`language`, `latencyMs`, `model`.

Code decides, the model only reports:
- `notice` is one fixed text (BA wording), present only when `restrictedTopics` is not empty; with
  `multiMaterial` (one material per ring) `reply` adds a fixed second sentence.
- `READY` needs `subject`, `placement`, `style` (and `subjectDetail` when the model says the subject
  is generic, always for cá / hoa / rồng / chim / lá); otherwise `NEED_INFO` with a code fallback
  question if the model gave none.
- Once those are known, optional questions are dropped and the turn is `READY` (defaults are named
  in `summary`). Only two questions survive: the layout of 2+ motifs (`pose`) and an ambiguous size
  wish (`detailAdjustments`).
- A restricted topic is kept only when the message itself has a word about it
  (`ring_design/topic_words.py`): the model sometimes repeated one from the history.
- When the subject changes ("con cá" -> "bông hoa", not "con cá" -> "cá koi"), the old subject's
  `subjectDetail`, `pose` and `count` are dropped, so the new kind is asked.
- Picked answers always win over the model; a field the model leaves empty keeps the previous value;
  `placement: OPEN_ENDS` forces `bandClosure: OPEN`.
- `meshyPrompt` = the model's English shape description (cut to 450 characters on a word) plus the
  fixed `Single-material monochrome metal ring, no color, no gemstones, no enamel, no text.
  No stone settings, no prongs, no empty bezels or holes. Wearable, smooth edges, no floating
  parts.` (stones are placed later anywhere in the studio, so the blank has no stone seats).
  Wearability thresholds in mm are checked by the
  workshop, not put in the prompt.
- `images` (up to 3 of `{role: MOTIF|REFERENCE, mediaType: image/jpeg|image/png, data: base64}`,
  at most 7 MB of base64 each) are the customer's pictures, sent again on every turn while the talk
  has them; each goes to Claude before the text, after a `Picture N (ROLE):` label. MOTIF: the
  thing in it becomes the motif (a logo or photo is turned into a stylized 3D shape, never engraved
  flat). REFERENCE (default): a ring design to follow (band, pattern, openwork, style); with no
  other subject the ring's own design is the subject ("nhẫn lưới rỗng đan chéo"), so a ring made
  only of a pattern needs no motif. The model ignores colours, materials,
  stones and text in them; a picture never carries a restricted topic. Pictures alone are a valid
  turn. Recognisable characters and logos are not blocked. A picture that gives nothing for the
  shape whatever its role (text or a document, too blurred, no object) is listed in
  `unusablePictures` (`{picture, reason: TEXT_OR_DOCUMENT|UNCLEAR|NO_SHAPE}`), never used, and
  `reply` gets a fixed sentence saying so; the caller keeps the picture and marks it.
- `copyRequested` is decided in code (`ring_design/copy_wish.py`): true when the message has a
  copy phrase ("làm giống", "giống ảnh/mẫu/cái này", "giống hệt", "y chang", "như ảnh", "copy",
  "like this", "exactly"…, with or without diacritics; "giống" alone, as in "cá giống koi", is not); when only an earlier message had one, the model says whether it was taken back;
  never for a picture alone; false without a usable picture. The caller then puts its "copy the
  picture" action first.
- `copyChanges` (only with `copyRequested`): what the customer wants changed on the pictured
  ring, in English shape words, at most 250 characters ("add a stylized dragon head on the top of
  the band"); null when the ring is wanted as it is. The caller's "recreate the pictured ring"
  prompt keeps everything else.
- `copyPictures` (only with `copyRequested`): the numbers of the REFERENCE pictures to copy (the
  one the customer chose, "Giống ảnh 2" -> `[2]`); `[]` means all of them. Usable REFERENCE
  pictures only.
- After 3 question rounds (`<question_rounds_used>`), code fills a missing `placement` with TOP
  and `style` with STYLIZED and drops questions about them.
- The language is decided in code (`ring_design/language.py`, like `guessLanguage` of the
  Experience consultation): a Vietnamese letter means `vi`; otherwise common vi/en words are
  counted; no clear winner, or a turn without text (chips, pictures), keeps the request
  `language`. The caller sends back the `language` of the last answer. Every text of the answer
  follows it; `meshyPrompt` is always English.

Errors: `400 INVALID_REQUEST`, `401 UNAUTHORIZED`, `422 RING_DESIGN_REFUSED` (model declined; ask
for another description), `502 RING_DESIGN_INVALID_OUTPUT` (invalid or truncated output, or
no `summary` / `meshyPrompt` twice: when every required field is known and no question is left but
the description is missing, Claude is asked once more with a reminder),
`503 LLM_UNAVAILABLE` (provider error, or `LLM_PROVIDER` is not `anthropic`), `504
RING_DESIGN_TIMEOUT`. Message text and pictures are never logged (only `pictures: <count>`).

Settings: `RING_DESIGN_MODEL` (default `claude-haiku-5-5`), `RING_DESIGN_EFFORT` (default `low`),
`RING_DESIGN_THINKING` (default `off`; `claude-sonnet-5-5` / `claude-opus-5-5` reject a disabled
thinking config and need `default`), `RING_DESIGN_TIMEOUT_SECONDS` (default 10), `RING_DESIGN_IMAGE_TIMEOUT_SECONDS` (default 20, for a
turn with a picture). The system prompt
is sent with `cache_control`.

Eval against the real API (costs money): `.venv/Scripts/python eval/ring_design_eval.py`
(`--only <id prefix>`, `--repeat N`); cases in `eval/ring_design_cases.json`. Manual tests: the
shape chat in the 3D design studio (`MEMORA/test/test-glb`, Concept step), which calls this route
through its own server proxy and uses `shapePrompt` (the description without the fixed tail,
since the studio adds its own material and proportion text).

### `needProfile` on `/v1/query`

Optional object with the same 14 slot keys (all optional, unknown keys rejected, no personal data).
Non-null values are added to the user prompt as a short block "Thông tin khách đã cung cấp"
(`language: en`: "What the customer told us") so the answer can use what the customer already said.
It changes nothing else: retrieval, mode and guardrails are the same.

## Storage and models

| Part | Production | Local dev / tests |
|---|---|---|
| Vectors | Qdrant (`QdrantVectorDBStorage`, DB decision D16) | `NanoVectorDBStorage` (files) |
| Graph | Neo4j 5.26 community (`Neo4JStorage`) | `NetworkXStorage` (files) |
| KV, doc status | JSON files in `LIGHTRAG_WORKING_DIR` (`/data` volume) | same |
| LLM | Claude `claude-haiku-5-5` (`LLM_PROVIDER=anthropic`, native SDK, `LLM_THINKING=off`, optional `LLM_EFFORT`) | same |
| Embedding | OpenRouter `baai/bge-m3`, dim 1024 (`EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY`) | same |

The `:free` embedding model is rate limited by OpenRouter (20 requests/min; 50/day for accounts
that bought less than 10 USD of credits, 1000/day otherwise). Every query and every indexing batch
uses embedding requests. A free model can also be withdrawn, which forces a full re-index with
another model.

`LLM_PROVIDER=openai` switches the LLM to any OpenAI-compatible API (OpenRouter, OpenAI); then the
embedding falls back to the LLM base URL and key when `EMBEDDING_*` are not set. With `anthropic`
the embedding provider must be set explicitly (Anthropic has no embeddings API). Claude goes through
the native SDK because the OpenAI-compatible endpoint rejects the `json_object` response format
LightRAG uses for keyword extraction.

`LLM_EFFORT` (Claude only) sets `output_config.effort`: `low`, `medium`, `high`, `xhigh`, `max`;
empty keeps the model default (`medium` on Haiku 5.5). `xhigh` and `max` need `LLM_THINKING=default`
because Claude accepts disabled thinking only at effort `high` or below. One value applies to both
indexing and answering.

`EMBEDDING_DIM` must match the embedding model. Changing the embedding model or dimension needs a
full re-index (delete every document, then index again).

## Run locally

```bash
cd services/lightrag
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     # Linux/macOS: .venv/bin/pip
# .env with the variables of deploy/secrets/lightrag.env.example; for files-only storage set
# LIGHTRAG_VECTOR_STORAGE=NanoVectorDBStorage, LIGHTRAG_GRAPH_STORAGE=NetworkXStorage,
# LIGHTRAG_WORKING_DIR=./.data
.venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8020 --env-file .env
```

Swagger at `http://127.0.0.1:8020/docs` when `LIGHTRAG_DOCS_ENABLED=true`.

```bash
.venv/Scripts/ruff check .
.venv/Scripts/python -m pytest -q
```

`tests/test_engine_lightrag.py` runs the real LightRAG library with file storages and a fake
LLM/embedding (no network) to check the wrapper against the actual API.

## Deploy (Mini PC)

`deploy/compose.yaml`, profile `lightrag`: `memora-qdrant`, `memora-neo4j`, `memora-lightrag`
on `memora-network`, no host ports. Secrets: `deploy/secrets/{lightrag,qdrant,neo4j}.env`
(see the `.example` files). Image `ghcr.io/<owner>/memora-lightrag:<sha|version>` is published by
`.github/workflows/lightrag.yml` on push to `main`.

```bash
LIGHTRAG_TAG=<sha> docker compose -f deploy/compose.yaml --profile lightrag up -d
```

## Package layout

```text
app/
  main.py            create_app(engine?, analyzer?): lifespan starts LightRagEngine + analyzer, docs toggle, routers
  analysis/          /v1/analyze: Analyzer protocol, Claude / OpenAI-compatible analyzers, prompts, schema
  api/               routes, shared-secret auth + X-Request-Id, envelopes, exception handlers
  core/              config (env validation), errors, JSON logging, version
  rag/               engine (LightRAG wrapper), extract (PDF/MD/TXT to text), prompts (guardrails)
  schemas/           request/response models
  storage/s3.py      read-only Garage access
```
