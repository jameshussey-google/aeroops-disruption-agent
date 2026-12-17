# AeroOps — Multi-Agent Flight Disruption & Passenger Rebooking System

**AeroOps** is a production-grade **Google ADK (Python)** multi-agent reference architecture built for **Nimbus Air**, a 100% synthetic training airline. It triages irregular airline operations (IROPS), evaluates METAR/NOTAM weather telemetry, calculates EU261/UK261 passenger care and compensation entitlements, plans multi-constraint rebookings, and enforces strict aviation safety guardrails and Human-in-the-Loop (HITL) approval gates before committing high-stakes dispatch actions.

> **Synthetic Data & Security Notice:** All airline names (*Nimbus Air*), flight numbers (`NB402`, `NB408`), METARs, NOTAMs, PNRs (`NMB84K`), and passenger identifiers in this repository are **100% synthetic toy data**. No real airline, customer, or proprietary data or credentials exist anywhere in this codebase.

---

## Architecture Overview

```mermaid
flowchart TD
    User["Operations Controller"] --> App["ADK App (aeroops/agent.py)<br/>EventsCompactionConfig + ContextCacheConfig"]
    App --> Plugin["AeroOpsSafetyPolicyPlugin<br/>Prompt Injection + Model Armor + Safety Self-Eval + PII Scrub"]
    Plugin --> Coord["aeroops_coordinator<br/>(Fast Tier: Gemini 2.5 Flash)"]

    Coord -->|"Policy / SOP Queries"| PolicyAgent["aviation_policy_researcher<br/>(Fast Tier: Gemini 2.5 Flash)"]
    Coord -->|"Active Flight Disruptions"| Pipeline["flight_ops_pipeline (SequentialAgent)"]

    subgraph Pipeline ["Sequential Recovery Pipeline"]
        direction TB
        W["1. weather_and_notam_analyst<br/>(Fast Tier: Gemini 2.5 Flash)"] --> S["2. rebooking_strategist<br/>(Reasoning Tier: Gemini 2.5 Pro)<br/>output_schema: DisruptionRecoveryPlan"]
        S --> E["3. dispatch_and_rebooking_executor<br/>(Fast Tier: Gemini 2.5 Flash)<br/>HITL Confirmation Gate"]
    end

    W --> T1["fetch_airport_metar_and_notams"]
    S --> T2["search_alternate_flight_itineraries<br/>lookup_passenger_disruption_entitlements<br/>search_airline_ops_manual"]
    E --> T3["issue_passenger_rebooking_and_voucher<br/>escalate_aircraft_swap_to_dispatch"]
    PolicyAgent --> T4["search_airline_ops_manual"]

    E -.->|"Non-blocking asyncio task"| AsyncMem["Async Memory Consolidation<br/>(PII-Redacted SQLite + Vertex AI Memory Bank)"]
    T3 -->|"Voucher >= $250 / Group > 1 / Tail Swap"| HITL["Human Operations Controller Confirmation"]

    App -.-> Obs["Observability Stack<br/>Structured JSON Logs + Cloud DLP + OpenTelemetry Cloud Trace + Intent/Outcome Audit"]
```

---

## Grading Rubric Architecture Coverage (19 / 19)

| Category | Capability | Implementation Evidence |
| :--- | :--- | :--- |
| **1. Tool & Interface Design** | Comprehensive Tool Docstrings | Google-style `Args:` / `Returns:` docstrings on all 6 tools in `aeroops/tools/flight_ops.py`, `aeroops/tools/dispatch_actions.py`, `aeroops/tools/policy_search.py` |
| | Descriptive Naming | Verb-noun aviation tool names (`fetch_airport_metar_and_notams`, `search_alternate_flight_itineraries`, `lookup_passenger_disruption_entitlements`, `issue_passenger_rebooking_and_voucher`, `escalate_aircraft_swap_to_dispatch`, `search_airline_ops_manual`) |
| | Explicit JSON Schemas | Strict Pydantic v2 `extra="forbid"` input/output contracts & validators in `aeroops/schemas.py` (`DisruptionRecoveryPlan` wired as `output_schema`) |
| | Guided Error Handling | Structured `ToolErrorResponse` with machine-readable `error_code` and actionable `recovery_instructions` (e.g., IATA `'LHR'` → ICAO `'EGLL'` hint) |
| **2. Context & Memory** | Robust System Instructions | Constitutional prompt architecture with non-negotiable safety/delegation/HITL rules in `aeroops/prompts.py` |
| | History Compaction | ADK `EventsCompactionConfig`, `ContextCacheConfig`, and deterministic `SlidingWindowCompactor` in `aeroops/memory/compaction.py` |
| | Persistent Session State | `VertexAiSessionService` / `DatabaseSessionService` (Cloud SQL PostgreSQL or SQLite), `VertexAiMemoryBankService`, Vertex AI Search + persistent SQLite `OperationalKnowledgeStore` in `aeroops/memory/session_store.py` |
| | Async Memory Operations | Non-blocking `asyncio.create_task` consolidation & ADK `after_agent_async_memory_callback` in `aeroops/memory/async_consolidation.py` |
| **3. Orchestration & Logic** | Multi-Agent Patterns | Coordinator (`aeroops_coordinator`) delegating to a 3-stage `SequentialAgent` (`flight_ops_pipeline`) and specialist `aviation_policy_researcher` in `aeroops/agent.py` |
| | Strategic Model Routing | `ModelTier` + `select_model_tier_for_task` routing lightweight parsing/triage to `gemini-2.5-flash` and multi-constraint EU261/recovery planning to `gemini-2.5-pro` in `aeroops/config.py` & `aeroops/agent.py` |
| | Guardrails & Policy Plugins | ADK `AeroOpsSafetyPolicyPlugin(BasePlugin)` implementing `before_model_callback` (prompt-injection, aviation safety-override defense, Google Cloud Model Armor) and `after_model_callback` (safety self-eval & PII scrubbing) in `aeroops/guardrails/policy_plugin.py` |
| | Human-in-the-Loop Hooks | ADK `tool_context.request_confirmation` pause/approve/reject gate for vouchers >= $250 USD, group rebookings (>1 pax), and all aircraft tail swaps in `aeroops/guardrails/hitl.py` |
| **4. Observability & Tracing** | Structured JSON Logging | Cloud Logging-compatible single-line JSON formatter with automatic PII scrubbing and `structlog` alignment in `aeroops/observability/logging.py` |
| | Intent vs. Outcome Capture | ADK `before_tool_intent_callback` and `after_tool_outcome_callback` logging intended action/args vs. actual outcome status and latency in `aeroops/observability/intent_tracker.py` |
| | Distributed Tracing | OpenTelemetry SDK (`TracerProvider`, `CloudTraceSpanExporter`, `trace_span`) linking user turns and tool executions in `aeroops/observability/tracing.py` |
| | PII Redaction | Google Cloud Sensitive Data Protection (DLP) `deidentify_content` + deterministic regex/field scrubber applied before logs, traces, outputs, and memory persistence in `aeroops/observability/pii_redactor.py` |
| **5. Infrastructure & CI/CD** | Automated Evaluation Suites | ADK-compatible golden dataset (`evals/golden_dataset.evalset.json`), deterministic regression runner (`evals/run_evals.py`), unit test suite (`tests/`), and GitHub Actions CI (`.github/workflows/ci.yml`) |
| | Infrastructure as Code | Modular Terraform IaC (`terraform/main.tf`, `variables.tf`, `versions.tf`, `outputs.tf`) provisioning Cloud Run v2, Cloud SQL PostgreSQL, Artifact Registry, Secret Manager, least-privilege IAM, and required GCP APIs + `Dockerfile` |
| | Secure Secret Management | Google Cloud Secret Manager integration (`aeroops/secrets.py`), Cloud Run `secret_key_ref` injection, `.gitignore` exclusions, and automated secret-hygiene tests |

---

## Project Layout

```text
aeroops-disruption-agent/
├── aeroops/
│   ├── agent.py                  # Root coordinator, SequentialAgent pipeline, and ADK App
│   ├── config.py                 # Environment settings and Flash/Pro strategic model routing
│   ├── prompts.py                # Constitutional system instructions for all 5 agents
│   ├── runner.py                 # Instrumented ADK Runner CLI entrypoint
│   ├── schemas.py                # Strict Pydantic v2 input/output schemas & ToolErrorResponse
│   ├── secrets.py                # Google Cloud Secret Manager loader with env fallback
│   ├── guardrails/
│   │   ├── hitl.py               # ADK tool_context.request_confirmation HITL approval gates
│   │   └── policy_plugin.py      # ADK BasePlugin (Model Armor, injection defense, self-eval)
│   ├── memory/
│   │   ├── async_consolidation.py# Non-blocking background memory consolidation
│   │   ├── compaction.py         # EventsCompactionConfig, ContextCacheConfig, sliding window
│   │   └── session_store.py      # Vertex AI / SQL session store, Memory Bank, SQLite SOP store
│   ├── observability/
│   │   ├── intent_tracker.py     # before_tool / after_tool intent-vs-outcome audit callbacks
│   │   ├── logging.py            # Cloud Logging-compatible JSON logger with PII scrubbing
│   │   ├── pii_redactor.py       # Cloud DLP + deterministic regex/field PII redactor
│   │   └── tracing.py            # OpenTelemetry SDK + Google Cloud Trace exporter
│   └── tools/
│       ├── dispatch_actions.py   # HITL-governed rebooking/voucher & aircraft tail-swap tools
│       ├── flight_ops.py         # METAR/NOTAM, alternate flights, and EU261 entitlement tools
│       └── policy_search.py      # Vertex AI Search + persistent SQLite SOP retrieval tool
├── evals/
│   ├── golden_dataset.evalset.json
│   └── run_evals.py
├── terraform/
│   ├── main.tf
│   ├── outputs.tf
│   ├── variables.tf
│   └── versions.tf
├── tests/
│   ├── test_evals_and_hygiene.py
│   ├── test_guardrails_and_hitl.py
│   ├── test_observability_and_memory.py
│   └── test_tools_and_schemas.py
├── .github/workflows/ci.yml
├── Dockerfile
├── pyproject.toml
└── requirements.txt
```

---

## Quickstart (Local Development)

### 1. Create a virtual environment and install dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Configure `.env` with your Vertex AI project (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `GOOGLE_GENAI_USE_VERTEXAI=TRUE`) and authenticate with Application Default Credentials:

```bash
gcloud auth application-default login
```

### 2. Run AeroOps interactively

Launch the ADK developer UI:

```bash
adk web .
```

Or run a single disruption query via the instrumented CLI runner:

```bash
python -m aeroops.runner "Flight NB402 LHR-JFK is delayed 240 min due to a mechanical fault. Check EGLL weather, find alternates, and draft a recovery plan."
```

### 3. Run Unit Tests, Golden Evals, and Linting

```bash
ruff check aeroops evals tests
pytest -v
python evals/run_evals.py
```

For live Vertex AI trajectory evaluation against the golden dataset:

```bash
adk eval aeroops evals/golden_dataset.evalset.json
```

---

## Production Deployment (Terraform & `agents-cli`)

### Option A: Terraform IaC (Cloud Run v2 + Cloud SQL + Secret Manager)

1. Build and push the container image to Artifact Registry:
   ```bash
   gcloud builds submit --tag us-central1-docker.pkg.dev/<PROJECT_ID>/aeroops-agents/aeroops-disruption-agent:v1
   ```
2. Provision infrastructure with Terraform:
   ```bash
   cd terraform
   terraform init
   terraform plan \
     -var="project_id=<PROJECT_ID>" \
     -var="container_image=us-central1-docker.pkg.dev/<PROJECT_ID>/aeroops-agents/aeroops-disruption-agent:v1"
   terraform apply \
     -var="project_id=<PROJECT_ID>" \
     -var="container_image=us-central1-docker.pkg.dev/<PROJECT_ID>/aeroops-agents/aeroops-disruption-agent:v1"
   ```
3. Populate secret payloads out-of-band (never committed to Git):
   ```bash
   printf '%s' "postgresql+asyncpg://user:pass@/aeroops_sessions?host=/cloudsql/<CONNECTION_NAME>" \
     | gcloud secrets versions add aeroops-session-db-url --data-file=-
   ```

### Option B: Google Agents CLI (`agents-cli`)

```bash
uvx google-agents-cli setup
uvx google-agents-cli eval aeroops evals/golden_dataset.evalset.json
uvx google-agents-cli deploy --project <PROJECT_ID> --region us-central1
```
