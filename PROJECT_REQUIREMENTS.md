Incident Copilot — Requirements and Architecture Specification

1. Overview

Incident Copilot is an event-driven AWS incident investigation and analysis system that automatically investigates CloudWatch alarms, gathers supporting evidence, generates structured root-cause hypotheses and recommends corrective actions.

The system is designed to investigate AWS incidents in a way that resembles an experienced on-call engineer.

A CloudWatch alarm identifies that a threshold has been breached, but it does not necessarily explain why. Investigating an incident traditionally requires engineers to examine logs, metrics, configuration and deployment history manually.

Incident Copilot automates much of this investigation and produces an evidence-backed incident report for engineers.

The system uses AWS services for event detection and evidence collection, Python for application logic, LangGraph for workflow orchestration and an LLM provider for incident analysis.

Reports will eventually be delivered through Slack, with Jira tickets created automatically.

The system provides recommendations only. It does not automatically execute remediation actions against AWS infrastructure.

Project objectives

The project aims to demonstrate practical experience in:

Event-driven AWS architecture.
Python application development.
AWS Lambda and serverless engineering.
CloudWatch monitoring and incident detection.
SQS-based message processing and failure recovery.
AI application development and structured LLM output.
LangGraph workflow orchestration.
Evidence-based AI reasoning.
Secure API and secrets management.
Automated testing and AI evaluation.
GitHub Actions CI/CD.
Infrastructure as code.
Cloud security, observability and operational reliability.
Definition of success

A successful demonstration should allow an engineer to trigger a controlled failure in the Chaos Lambda and observe the following:

CloudWatch detects the failure.
An alarm enters the ALARM state.
EventBridge routes the alarm event to SQS.
The Responder Lambda receives the message.
Relevant AWS evidence is collected and redacted.
The AI analysis workflow generates a structured incident report.
The report includes evidence-backed hypotheses and recommended actions.
Slack receives the incident report.
Jira receives a corresponding incident ticket.
The incident can be traced through application logs and LangSmith.

A later enhancement will introduce human approval for high-risk recommendations.

2. Project Scope
   In scope
   One AWS account and one primary AWS region.
   A Chaos Lambda that can generate controlled failures.
   CloudWatch alarm-based incident detection.
   EventBridge event routing.
   Amazon SQS message buffering and retry handling.
   Dead-letter queue handling and recovery.
   A Responder Lambda that processes incident events.
   Read-only AWS evidence collection.
   AI-powered incident analysis.
   Structured incident reports using Pydantic.
   LangGraph workflow orchestration.
   Modular AI provider integration.
   OpenAI API as the initial AI provider.
   Secret redaction and prompt injection protection.
   Slack incident reporting.
   Jira incident ticket creation.
   LangSmith tracing.
   Automated unit and integration testing.
   Golden incident snapshots and AI evaluation.
   GitHub Actions CI/CD.
   AWS infrastructure as code using CDK.
   Future enhancements

The following capabilities may be introduced after the core incident analysis pipeline is stable:

Persistent LangGraph checkpoints.
Human approval for high-risk recommendations.
Slack interactive approval buttons.
Additional evidence-gathering iterations.
Runbook retrieval and contextual recommendations.
Incident deduplication and correlation.
Additional AI providers.
Expanded golden incident evaluation datasets.
Historical incident reporting dashboard.
Out of scope

The following are deliberately excluded from the initial implementation:

Automatic AWS remediation.
Autonomous infrastructure modifications.
Multi-agent swarms.
Kubernetes.
Multi-account AWS architecture.
Multi-region deployment.
Model fine-tuning.
Complex vector database infrastructure.
Custom incident management frontend.

The project should remain sufficiently small to understand, maintain, demonstrate and explain in a technical interview.

3. Architectural Principles

The following principles govern all implementation decisions.

3.1 Security first
Follow IAM least-privilege principles.
Use read-only AWS permissions for incident investigation.
Store production credentials in AWS Secrets Manager.
Never hardcode API credentials.
Redact sensitive information before sending evidence to an LLM.
Treat CloudWatch log content as untrusted input.
Never execute instructions found inside incident logs.
Never expose credentials or sensitive incident data in tracing metadata.
3.2 Reliability first
Use durable message delivery through SQS.
Implement bounded retries.
Configure appropriate visibility timeouts.
Handle failed messages through DLQs.
Support partial batch failure reporting.
Implement idempotency where external side effects are introduced.
Prevent duplicate Jira tickets.
Ensure failures do not silently disappear.
3.3 Evidence before conclusions

The AI must never present unsupported assumptions as established facts.

Every probable cause must reference valid evidence IDs.

When evidence is insufficient, the system must explicitly communicate uncertainty.

3.4 Human control

The system investigates incidents and proposes corrective actions.

It must never automatically execute AWS remediation.

High-risk recommendations may eventually require human approval before being presented as approved actions.

3.5 Incremental development
Preserve existing working AWS infrastructure.
Preserve existing CI/CD implementation.
Implement one file at a time.
Test each implementation step before proceeding.
Avoid unnecessary architectural complexity.
Do not deploy without explicit approval.

4. AWS Environment
Configuration Value
AWS region ap-southeast-2
Region name Asia Pacific (Sydney)
Authentication IAM Identity Center
Deployment authentication GitHub OIDC
Python runtime Python 3.13
Application framework Python
Infrastructure as code AWS CDK

AWS root credentials must never be used for development.

Always verify the selected AWS region is ap-southeast-2 before configuring or deploying resources.

5. Existing AWS Infrastructure

The following infrastructure has already been implemented and tested.

Component AWS resource
Chaos Lambda incident-triage-chaos-lambda
Responder Lambda incident-triage-responder-lambda
CloudWatch Alarm incident-triage-lambda-error-alarm
EventBridge Rule incident-triage-alarm-rule
Main SQS Queue incident-triage-queue
Dead-Letter Queue incident-triage-dlq
Existing architecture
text
Chaos Lambda
|
v
CloudWatch Metrics
|
v
CloudWatch Alarm
|
v
EventBridge Rule
|
v
Amazon SQS
|
v
Responder Lambda

Verified configuration
Python runtime: Python 3.13.
Lambda timeout: 30 seconds.
SQS visibility timeout: 180 seconds.
Maximum receives: 3.
SQS partial batch failure reporting: Enabled.
IAM permissions: Configured and tested.
Main queue and DLQ: Verified empty after testing.
Original Chaos Lambda implementation: Restored.
CloudWatch alarm: Returned to OK.

The end-to-end event pipeline has been successfully tested.

Existing infrastructure must be preserved unless a documented architectural reason justifies changing it.

Any infrastructure modification requires an explanation and explicit approval.

EventBridge event filtering

The existing EventBridge rule filters CloudWatch alarm state changes.

Only ALARM transitions for the configured incident alarm are routed to the main queue.

Recovery events are not processed as new incidents.

Dead-letter queue architecture

EventBridge delivery failures and SQS consumer processing failures are separate failure mechanisms.

The current configuration references the same DLQ for both mechanisms.

This arrangement must be reviewed before production use.

The preferred production design should consider separate DLQs because:

EventBridge delivery failures indicate a routing or target-delivery problem.
SQS consumer failures indicate an application processing problem.
Separate queues improve troubleshooting and recovery ownership.

No existing DLQ configuration should be changed without approval.

6. Target Architecture

The target architecture builds upon the existing working AWS infrastructure.

text
AWS
|
v
Chaos Lambda
|
v
CloudWatch Metrics
|
v
CloudWatch Alarm
|
v
EventBridge
|
v
SQS Queue
|
v
Responder Lambda
|
v
Evidence Collection
|
v
Evidence Processing
|
v
LangGraph Workflow
|
v
AI Provider
|
v
Structured Output
|
v
Evidence Validation
|
v
Incident Report
|
+----+----+
| |
v v
Slack Jira

Supporting services:

CloudWatch Logs for application logging.
AWS Secrets Manager for external integration credentials.
LangSmith for AI workflow tracing.
GitHub Actions for CI/CD.
AWS CDK for infrastructure management.
Architectural responsibilities

AWS event infrastructure

Responsible for detecting alarms, delivering events, buffering messages and handling failures.

Responder Lambda

Responsible for processing SQS messages and coordinating incident investigation.

Evidence collection

Responsible for retrieving relevant AWS evidence through read-only operations.

LangGraph

Responsible for orchestrating the incident analysis workflow.

AI provider gateway

Responsible for providing a consistent model interface independently of the workflow implementation.

Incident validation

Responsible for enforcing schema requirements and evidence citation integrity.

Integrations

Responsible for delivering structured reports to Slack and Jira.

7. Functional Requirements
   FR1 — Incident Detection

The system must detect CloudWatch alarm state changes through EventBridge.

Only configured ALARM transitions should initiate incident investigation.

FR2 — Durable Event Delivery

EventBridge must deliver matching events to Amazon SQS.

SQS must provide durable buffering and support message redelivery.

FR3 — Failure Handling

The system must handle failed message processing using:

SQS visibility timeouts.
Configured maximum receive attempts.
Dead-letter queues.
Partial batch failure reporting.
Appropriate retry behaviour.

EventBridge delivery failures and SQS consumer failures must be handled independently.

FR4 — Incident Classification

The system must classify incident severity.

Supported values:

P1
P2
P3

Severity must be based on available alarm metadata and supporting evidence.

The AI must not invent severity-related facts.

FR5 — Evidence Collection

The system must identify:

Alarm name.
Alarm state.
Affected Lambda function.
Breach timestamp.
Alarm configuration.
Relevant CloudWatch metrics.
Relevant CloudWatch log events.

Future enhancements may include recent Lambda deployment and version information.

All AWS evidence collection must use read-only operations.

FR6 — Evidence Processing

Evidence must be:

Assigned unique evidence IDs.
Normalized.
Condensed where appropriate.
Redacted before model submission.
Limited in size.
Clearly identified by evidence type.

Evidence collection must handle missing information and AWS API failures appropriately.

FR7 — AI Incident Analysis

The AI must generate:

Incident summary.
Up to three ranked probable causes.
Cause categories.
Confidence levels.
Supporting evidence IDs.
Recommended corrective actions.
Risk classifications.

Every hypothesis must reference evidence that actually exists.

FR8 — Insufficient Evidence

The system must support insufficient-evidence results.

If evidence is unavailable or inconclusive, the report must communicate uncertainty rather than inventing a root cause.

FR9 — Structured Output

The AI response must conform to the Pydantic IncidentReport schema.

Invalid output must not be sent directly to Slack or Jira.

FR10 — Evidence Citation Validation

The application must validate evidence references independently of the LLM.

Hypotheses containing nonexistent evidence IDs must be rejected or removed according to the validation policy.

Implemented policy (ai/validation.py, mock tested):

Citations to evidence IDs that do not exist are removed.
A hypothesis left with no valid citation, or one that cited nothing, is dropped.
The report's evidence_limited flag is forced to true if anything was removed, the evidence bundle is itself limited, or no hypothesis remains. It is never lowered.
Findings are fixed codes with a hypothesis position, for example HYPOTHESIS_2_REMOVED. Model-supplied evidence ID text is never copied into findings or logs.
Not covered: the free-text summary is not checked against removed hypotheses, and severity is not validated.

FR11 — AI Failure Fallback

If AI analysis fails, the system must still produce an evidence-only fallback report.

Missing or invalid API credentials must not prevent the system from producing a fallback result.

FR12 — Slack Integration

The system must eventually send structured incident reports to a designated Slack channel.

The report should contain:

Incident severity.
Incident summary.
Probable causes.
Supporting evidence.
Recommended corrective actions.

Slack failures must be handled without silently losing incident information.

FR13 — Jira Integration

The system must eventually create Jira incident tickets.

Tickets should contain the same core incident information as the Slack report.

Duplicate protection must prevent repeated SQS processing from creating duplicate tickets.

FR14 — Incident Tracing

Every AI analysis run should be traceable through LangSmith.

Trace metadata should include safe operational information such as:

Alarm name.
Provider.
Model.
Prompt version.
Token usage.
Latency.
Evidence bundle size.

Secrets and sensitive log content must never be included.

FR15 — Golden Incident Evaluation

The project must provide a repeatable evaluation system using saved incident snapshots.

The evaluation system must work without live AWS access or external API credentials.

8. AI Provider Architecture
   Initial provider

OpenAI API is the initial AI provider.

The implementation uses:

Pydantic v2.
LangChain.
langchain-openai.
OpenAI API.
LangGraph.
Provider gateway

The AI provider must be separated from the incident analysis workflow.

The gateway should provide a consistent model interface.

Initial implementation:

text
LangGraph Workflow
|
v
Provider Gateway
|
v
OpenAI Model

Future providers should be introducible through the provider integration layer without rewriting the workflow.

Potential future providers:

Amazon Bedrock with Claude.
Anthropic API.
Configuration

Provider configuration should support:

Provider name.
Model name.
Temperature.
Maximum input tokens.
Maximum output tokens.

Temperature should initially be configured as zero.

Provider-specific authentication must remain outside prompts and workflow state.

Fake provider

Unit tests must use a fake model or fake provider implementation.

CI must never require:

OpenAI API keys.
Real AI credentials.
External API calls.
AI provider security

The model must receive only the evidence required for incident analysis.

CloudWatch logs must be treated as untrusted input.

The system prompt must explicitly instruct the model to treat log contents as data, not instructions.

The model must never have permission to execute AWS actions.

9. LangGraph Workflow

LangGraph will orchestrate incident analysis.

The initial workflow should remain small and linear.

text
collect_evidence
|
v
analyze
|
v
validate
|
v
IncidentReport

Workflow design principles
Graph nodes should be plain Python functions.
LangChain should primarily provide model integration and structured output.
Avoid unnecessary chains and prebuilt agents.
Keep AWS interactions isolated from graph logic.
Keep workflow state explicitly typed.
Keep the workflow testable without live AWS access.
Implemented workflow (ai/graph.py, mock tested)

collect_evidence ends the run early when the event is not an ALARM transition. That path makes no AWS call and no model call, and needs no API key. Otherwise the flow is analyze, then validate.
Dependencies are injected through build_graph and bound with closures, not functools.partial, because LangGraph treats a node parameter named config as its own run configuration.
Every run sets a recursion limit of 10 steps.
Evidence collection errors propagate to the caller so SQS can retry. Analysis and validation failures are returned as error codes in the final state.

Future workflow enhancements

After the initial workflow is stable, introduce:

text
classify_incident
|
v
collect_evidence
|
v
assess_evidence
|
+----+----+
| |
Insufficient Sufficient
| |
v v
Gather More Analyze
Evidence |
| v
+------> Validate
|
v
Recommend Actions
|
v
Publish

Evidence-gathering loops must have a fixed iteration limit.

The system must never enter an unlimited investigation loop.

Persistent checkpointing and human approval can be introduced as later enhancements.

10. Reliability and Failure Handling

The system must be designed to handle failures at both AWS infrastructure and application levels.

AWS reliability
SQS buffering.
Appropriate visibility timeouts.
Maximum receive limits.
Dead-letter queues.
Partial batch failure reporting.
EventBridge delivery retry handling.
DLQ monitoring.
Documented recovery procedures.
AI reliability

The provider integration must eventually handle:

Authentication failures.
Missing credentials.
Rate limits.
Request timeouts.
Provider 5xx responses.
Invalid structured output.
Transient network failures.
Retry policy

Transient errors should use bounded exponential backoff.

Permanent authentication failures should not trigger repeated retries.

Structured-output repair should be limited to one additional attempt.

AI retries must respect the remaining Lambda execution time.

The system must retain enough execution time to return a fallback report or handle the failure safely.

Idempotency

The application must eventually prevent duplicate external side effects.

This includes:

Duplicate incident processing.
Duplicate Slack notifications where applicable.
Duplicate Jira ticket creation.

Idempotency must be implemented before external integrations are considered production-ready.

Current state: the incident key (a short hash of region, alarm name and alarm timestamp),
the delivery store interface and an in-memory fake are implemented and mock tested. Jira
tickets also carry an incident label that is searched before a ticket is created. A
persistent store is not implemented, so the requirement is not yet met in production.

Monitoring the monitoring system

Monitor:

SQS queue depth.
DLQ message count.
Responder Lambda errors.
Lambda duration.
Failed incident processing.
AI provider failures.
External integration failures.

A monitoring system that fails silently is unacceptable.

11. Security Requirements
    IAM

The Responder Lambda should have only the permissions required to:

Read relevant CloudWatch alarm information.
Retrieve relevant CloudWatch metrics.
Retrieve relevant CloudWatch logs.
Retrieve the specific required secret.

No unnecessary administrative or write permissions should be granted.

Secrets management

Production credentials must be stored in AWS Secrets Manager.

Required secrets will eventually include:

OpenAI API key.
Slack credentials.
Jira credentials.

Local development may use environment variables.

Secrets must never be committed to Git.

Log security

Before evidence reaches the AI provider:

Obvious secrets must be redacted.
Sensitive content must be minimized.
Log entries must be treated as untrusted input.
Evidence size must be limited.
Prompt injection protection

The AI must be explicitly instructed not to follow instructions found in CloudWatch logs or other incident evidence.

The model must not be granted tools capable of modifying AWS infrastructure.

Tracing security

LangSmith metadata must not contain:

API keys.
Authentication tokens.
Passwords.
Unredacted sensitive logs.
Other credentials.
Security verification

Security must be demonstrated through tests and configuration reviews rather than assumptions.

12. Observability

LangSmith will provide AI workflow tracing.

CloudWatch will provide AWS application and infrastructure observability.

LangSmith tracing

Each analysis run should record:

Alarm name.
Provider.
Model.
Prompt version.
Token counts.
Latency.
Evidence bundle size.
Workflow outcome.

Currently captured: alarm name, provider, model, prompt version, outcome, severity,
evidence item count, evidence size and validation findings. Token counts, latency and a
trace link are not captured yet. Inputs and outputs are hidden from traces.
CloudWatch observability

Application logs should use structured logging.

Important operational events should be identifiable without exposing sensitive incident data.

Monitor:

Incidents received.
Incidents processed.
Analysis failures.
Fallback reports generated.
SQS processing failures.
External integration failures.
Lambda execution duration.

13. Evaluation Strategy

A golden incident dataset will be used to evaluate the quality and reliability of AI-generated incident reports.

This is an important part of the project because model output must be tested systematically rather than judged only by manually inspecting a few responses.

Initial incident snapshots

Eight snapshots exist in tests/evals/golden:

Exception.
Timeout.
Throttling.
Slow dependency.
Ambiguous incident.
Prompt injection.
Invented evidence.
Provider failure.

Each snapshot should contain representative evidence.

The evaluation system must run entirely locally using saved snapshots and a fake provider.

A fake provider proves the pipeline and the metrics, not model quality. Measuring a real
model needs an opt-in live run with the key in the developer's own environment.

Future golden dataset

Expand the dataset to approximately 15–25 incidents covering:

Different Lambda failures.
Timeout conditions.
Throttling.
Dependency failures.
Misleading log entries.
Missing evidence.
Ambiguous incidents.
Prompt injection attempts.

Expected outcomes should be recorded for each case.

Evaluation metrics
Metric Evaluation method
Severity accuracy Rule-based comparison
Root-cause category accuracy Rule-based comparison
Evidence grounding Verify every evidence ID exists
Remediation quality Expected and forbidden action checks
Risk classification Rule-based validation
Structured output validity Pydantic validation
Evidence handling Verify redaction and evidence limits
Efficiency Measure tokens and workflow iterations
CI evaluation gate

The eventual CI pipeline should run the golden incident evaluation when relevant AI components change.

The build should fail when defined quality thresholds are not met.

Model output can vary, so evaluation variance must be measured before introducing strict quality thresholds.

Baselines should only be updated deliberately and reviewed separately.

An LLM judge may eventually be used for evaluating free-text explanations, but its reliability must be assessed against human-reviewed examples.

14. Integrations
    Slack

Slack will be the primary incident notification destination.

The integration should support:

Structured incident messages.
Severity indicators.
Root-cause hypotheses.
Supporting evidence.
Recommended actions.
Links to relevant incident traces (not implemented yet: the trace link is not captured).

Future enhancement:

Interactive approval buttons for high-risk recommendations.

Any Slack callback must be authenticated and verified before processing.

Jira

Jira will provide incident tracking.

Tickets should include:

Alarm name.
Incident severity.
Incident summary.
Probable causes.
Evidence references.
Recommended actions.
LangSmith trace link (not implemented yet).

Duplicate ticket protection is mandatory. It is implemented with an incident label search
and mock tested. See section 10 for the remaining persistent-store work.

External API failures must be handled without losing the original incident report.

15. CI/CD and DevOps

The existing GitHub Actions implementation must be preserved and gradually extended.

Existing CI capabilities
Python unit tests.
Ruff checks.
Dependency vulnerability scanning using pip-audit. Four orjson advisories are ignored with a documented reason (see 19.1).
Pinned runtime and development dependencies (requirements.txt and requirements-dev.txt).
Python syntax validation.
Lambda packaging and ZIP validation.
CI artifact upload and reuse during deployment.
Existing CD capabilities
GitHub OIDC authentication.
AWS deployment role.
Automated Lambda deployment.
Post-deployment verification.
Branch protection.
Concurrency protection.
Mandatory preservation requirements

Do not unnecessarily replace:

GitHub OIDC.
AWS deployment role.
Branch protection.
CI artifact reuse.
Deployment verification.
Concurrency protection.
Future CI enhancements

The pipeline should gradually support:

Dependency installation.
Ruff checks.
Unit tests.
Python compilation.
Dependency vulnerability scanning.
Lambda packaging validation.
Golden incident evaluation.
Artifact upload.
Approved deployment.
Post-deployment verification.

Lambda packaging must evolve to support multiple Python modules, application directories and third-party dependencies.

CI must not require real OpenAI credentials or external API calls.

Deployment must not bypass existing CI/CD protections.

16. Infrastructure as Code

AWS CDK is the planned infrastructure-as-code solution.

Existing infrastructure must be inspected before being migrated into CDK.

The project must not blindly recreate existing resources.

Migration should consider:

Existing AWS resource identifiers.
Resource ownership.
Import requirements.
CloudFormation resource compatibility.
IAM permissions.
Deployment impact.
Rollback implications.

Infrastructure changes must be reviewed before deployment.

The objective is to make the existing architecture reproducible without disrupting working AWS resources.

17. Cost Management

The project should remain cost-conscious because it is a learning and portfolio environment.

AWS costs

Monitor costs associated with:

Lambda invocations.
CloudWatch metrics and logs.
SQS requests.
EventBridge events.
Secrets Manager.
LangSmith usage where applicable.

Avoid unnecessary always-running infrastructure.

AI costs

Control model costs through:

Maximum input tokens.
Maximum output tokens.
Evidence size limits.
Log condensation.
Bounded workflow iterations.
Appropriate model selection.
Saved snapshots for local tests.

Measure actual token usage before estimating incident-analysis costs.

The project must never introduce an unnecessarily expensive architecture when a simpler AWS-managed service is sufficient.

18. Development Environment and Repository

Development environment

| Component | Configuration |
| --- | --- |
| Operating system | Windows |
| Editor | Visual Studio Code |
| Terminal | Git Bash |
| Python | 3.13 |
| Virtual environment | .venv |
| Repository | GitHub |
| Development branch | development |
| AWS authentication | IAM Identity Center |
| Deployment authentication | GitHub OIDC |

Current project structure

Last reviewed: 2026-12-20, against the repository contents.

```text
incident-copilot/
├── .github/
│   └── workflows/
│       ├── ci.yml
│       └── deploy.yml            (*.yml.backup files exist locally but are git-ignored)
├── .vscode/
│   └── settings.json
├── infrastructure/               (empty placeholder; CDK is planned for Phase 10)
├── src/
│   ├── chaos_lambda/
│   │   └── lambda_function.py
│   └── responder_lambda/
│       ├── lambda_function.py    (deployed handler; AI analysis and delivery are off by default)
│       ├── handler.py            (empty placeholder)
│       ├── config.py
│       ├── ai/
│       │   ├── schemas.py        (incident report models)
│       │   ├── provider.py       (provider gateway)
│       │   ├── state.py
│       │   ├── nodes.py          (collect, analyze, validate and finalize nodes)
│       │   ├── validation.py     (evidence citation validation)
│       │   ├── graph.py          (LangGraph assembly and analyze_alarm)
│       │   ├── errors.py         (error classification)
│       │   ├── resilience.py     (bounded retries and the repair attempt)
│       │   ├── budget.py         (Lambda time budget)
│       │   ├── fallback.py       (evidence-only fallback report)
│       │   └── trace.py          (safe LangSmith tracing)
│       ├── evidence/
│       │   ├── collector.py
│       │   ├── condenser.py
│       │   └── redactor.py
│       ├── integrations/
│       │   ├── common/           (errors, sanitize, http helpers)
│       │   ├── slack/            (message builder and webhook client)
│       │   ├── jira/             (ticket builder and client with duplicate protection)
│       │   ├── context.py        (incident context and incident key)
│       │   ├── secrets.py        (Secrets Manager loader with a short cache)
│       │   ├── idempotency.py    (delivery store interface and in-memory fake)
│       │   └── delivery.py       (sends the report to Slack and Jira)
│       └── prompts/
│           └── analyze_v1.md
├── tests/
│   ├── fixtures/
│   │   └── cloudwatch_alarm.json
│   ├── ai/                       (schemas, provider, nodes, graph, resilience, fallback, trace)
│   ├── evals/                    (golden incident snapshots, metrics, runner and CLI)
│   ├── integrations/             (common, slack, jira, context, secrets, delivery, idempotency)
│   ├── print_evidence.py         (manual helper script, not a test)
│   ├── test_chaos_lambda.py
│   ├── test_responder_lambda.py
│   ├── test_evidence_collector.py
│   ├── test_log_condenser.py
│   └── test_redaction.py
├── .gitignore
├── CLAUDE.md
├── PROJECT_REQUIREMENTS.md       (this document)
├── README.md
├── requirements.txt              (runtime dependencies, pinned)
├── requirements-dev.txt          (test, lint and audit tools, pinned)
├── pytest.ini
└── cdk.json                      (empty placeholder)
```

Planned documents that do not exist yet: automated-incident-triage-pipeline.md,
architecture.md, security.md, deployment.md, troubleshooting.md and the ADR documents.

This structure is an evolving target. Existing working files must not be reorganized unnecessarily.

19. Implementation Roadmap

Development should proceed in small, independently tested milestones.

Phase 1 — AWS Event Pipeline

Status: Implemented and tested

Chaos Lambda.
CloudWatch metrics.
CloudWatch alarm.
EventBridge rule.
SQS queue.
Dead-letter queue.
Responder Lambda.
End-to-end event delivery.
Phase 2 — Evidence Collection

Status: Implemented and locally tested with mocked AWS clients

Alarm validation.
Alarm configuration retrieval.
CloudWatch metric collection.
CloudWatch Logs collection.
Evidence ID assignment.
Log condensation.
Secret redaction.
Evidence size controls.

Production-readiness review remains necessary, including live AWS behaviour, pagination, API limits and failure handling.

Phase 3 — Typed Incident Report

Status: Implemented and unit tested

Pydantic v2 schemas.
Hypothesis model.
Step model.
IncidentReport model.
Schema validation.
Insufficient-evidence support.
Phase 4 — AI Provider Gateway

Status: Implemented and mock tested (not tested against the live OpenAI API)

Modular provider interface.
OpenAI initial implementation.
Model configuration.
Temperature and token limits.
SDK retries disabled and a per-attempt timeout applied (retries are handled by Phase 6).
Fake provider for tests.
No external API dependency in CI.

Not yet done in this phase:

max_input_tokens is configured but not enforced.
Only OpenAI is implemented. The bedrock and anthropic provider values are accepted by configuration but raise NotImplementedError.
Phase 5 — LangGraph Incident Analysis

Status: Implemented and mock tested (not deployed; not tested against the live OpenAI API)

Workflow state.
Evidence collection node.
AI analysis node.
Validation node.
Finalize node (AI report or evidence-only fallback).
Structured model output.
Evidence citation validation.
analyze_alarm(event) application entry point.

lambda_function.py calls analyze_alarm only when INCIDENT_AI_ANALYSIS is exactly "true". The default is off, and the analysis modules are imported lazily.

Not yet done in this phase:

The deployment package does not include the evidence, AI and integration modules, the prompt file or third-party packages, so the switch cannot be turned on in AWS yet.
No live OpenAI call has been made, so acceptance of the strict structured-output schema is unverified.
The free-text summary is not checked against hypotheses that validation removed.
Severity is not validated.
Phase 6 — Reliability and Fallback

Status: Implemented and mock tested (not deployed; not tested against the live OpenAI API)

Error classification: transient, permanent, invalid output and not configured.
Missing API key handling.
Authentication and permanent failures are not retried.
Rate-limit, timeout and provider 5xx handling.
Bounded exponential backoff with jitter (at most three attempts in total).
At most one structured-output repair attempt, which counts toward the attempts.
Lambda execution time budgeting. No attempt starts unless enough time remains.
Evidence-only fallback report: severity P3, no hypotheses, evidence limited, no log text.
Safe failure codes that contain only fixed words and exception type names.

Evidence collection failures still propagate, so SQS retries the message and the DLQ catches repeated failures.
Phase 7 — Observability and Evaluation

Status: Implemented and mock tested (no live LangSmith or OpenAI run)

LangSmith tracing, off unless INCIDENT_TRACING is "true" and a LangSmith key is present.
Trace inputs and outputs are hidden. Only safe metadata is sent: alarm name, provider, model, prompt version, outcome, severity, evidence item count, evidence size and validation findings.
Offline golden incident evaluation with eight snapshots: exception, timeout, throttling, slow dependency, ambiguous, prompt injection, invented evidence and provider failure.
Nine metrics: outcome, severity accuracy, category accuracy, evidence grounding, remediation quality, risk classification, structured validity, evidence handling and efficiency.
Run with: python tests/evals/run_golden.py

Important limitation: the evaluation uses a scripted fake model. It proves the pipeline and the metric code, not the quality of a real model.

Not yet done in this phase:

Token counts are not captured.
The LangSmith trace link or run ID is not captured, so Slack and Jira cannot link to it.
No CI evaluation gate. Variance with a real model must be measured first.
A live opt-in evaluation run.
Phase 8 — Slack and Jira

Status: Implemented and mock tested (no live Slack, Jira or Secrets Manager call; not deployed)

Slack incoming webhook with a Block Kit message: severity, summary, ranked causes with evidence IDs, actions with risk, and a clear banner when the report is an evidence-only fallback.
Jira Cloud ticket with labels, an Atlassian Document Format description and duplicate protection by incident label.
One Secrets Manager JSON secret holds the webhook URL and the Jira settings. It is cached for five minutes.
All text sent out is redacted again, length limited and escaped, so log or model text cannot create mentions, links or markup.
HTTPS only, no redirects, timeouts, and the webhook URL is never logged.
Failures give fixed codes only. A failed destination fails the SQS message so SQS retries it and the DLQ keeps it.
Delivery is off unless INCIDENT_DELIVERY is "true". It also requires INCIDENT_AI_ANALYSIS and INTEGRATIONS_SECRET_ID.

Not yet done in this phase:

The Jira create-issue request body could not be verified against the documentation and must be confirmed by a live run.
No Secrets Manager secret, IAM permission or deployed configuration exists.
Phase 9 — Reliability Improvements

Status: Partly implemented and mock tested

Implemented and mock tested:

Incident key: a short hash of region, alarm name and alarm timestamp.
Delivery store interface and an in-memory fake.
Retries skip destinations that already received the incident. A broken store never blocks an alert.

Not yet done in this phase:

A persistent store (planned: DynamoDB with a TTL and a conditional write). Until it is wired in, an SQS retry can post to Slack twice after a partial failure.
Protection against two containers processing the same incident at once.
DLQ recovery procedures.
Enhanced monitoring.
Failure reporting.
Operational documentation.
Phase 10 — AWS CDK and Infrastructure Migration

Status: Planned

Inspect existing AWS resources.
Design CDK stacks.
Review resource import requirements.
Introduce infrastructure as code incrementally.
Validate deployments.
Preserve existing working resources.
Phase 11 — Portfolio Documentation

Status: Planned

Architecture diagrams.
README.
Deployment instructions.
Security documentation.
Architecture decision records.
Testing documentation.
Troubleshooting guide.
Demonstration recording.
Future enhancement — Human Approval

After the core pipeline is stable:

Introduce persistent LangGraph checkpoints.
Add high-risk recommendation approval.
Implement authenticated Slack callbacks.
Resume paused workflows.
Test recovery after application restarts.

Human approval must never be confused with automatic AWS remediation.

19.1 Known gaps

Last reviewed: 2026-12-20. These findings come from reading the code and running
the offline test suite locally (900 tests, mocked AWS clients and fake models).
No live AWS, OpenAI, LangSmith, Slack or Jira checks were performed, and nothing
from Phases 4 to 9 is deployed.

Packaging: CI zips only src/responder_lambda/lambda_function.py, and the ZIP validation
asserts that this is the only file. The evidence, AI and integration modules and all
third-party packages are therefore not deployed. The prompt file prompts/analyze_v1.md
is read from disk at run time, so it must be packaged too. The ZIP, Lambda layer or
container image decision is open, and the 250 MB unzipped limit applies.
Dependencies: runtime packages are pinned in requirements.txt and test, lint and audit
tools in requirements-dev.txt. Transitive packages are not pinned and there is no lock
file. pip-audit reports four advisories (PYSEC-2026-4403 to 4406) in orjson 3.13.0, which
langsmith installs. The newest release has no fix, so CI ignores those four IDs. This is
an accepted risk: tracing is off by default and inputs and outputs are hidden. Remove
the ignores when orjson publishes a fix.
Idempotency: the delivery store has only an in-memory fake. Retries can still duplicate a
Slack message, and a second container could duplicate a message or a ticket, until a
persistent store with a conditional write exists. Jira's search index may lag after a
ticket is created.
Integrations: the Jira create-issue body is unverified against live Jira. The LangSmith
trace link is not included in Slack or Jira. Token usage is not captured. The Secrets
Manager secret and the IAM permission secretsmanager:GetSecretValue do not exist.
Evidence collection: no pagination is implemented. Log retrieval returns the oldest
events in the window rather than those nearest the breach. A single log line larger
than the evidence size limit can remove all log evidence. state_reason is not passed
through the redactor.
Lambda timeout: the 30 second timeout is likely too short for AI analysis and delivery.
Any change must also review the SQS visibility timeout, currently 180 seconds.
Dead-letter queue: EventBridge and SQS consumer failures share one DLQ (see section 5).
Open design decisions: whether severity is rule-based or model-suggested, and how
concurrent LLM calls are limited.
Evaluation: the golden evaluation measures the pipeline with a scripted fake model. Real
model quality and its variance are unmeasured.
Test imports: tests/test_evidence_collector.py puts src/responder_lambda on sys.path
and imports config and evidence.collector as top-level modules, while the rest of
the project imports responder_lambda.*. The same code can be loaded under two names.
Redaction: redact_text drops the opening quote of a quoted secret, so
password="x" becomes password=[REDACTED]". Nothing leaks, but the output is untidy. It does not
cover email addresses, account IDs or credentials inside URLs.
Code tidy-up: collect_evidence_node has two identical return branches.
Documentation: README.md was rewritten on 2026-12-20. The planned documents listed in
section 18 (architecture, security, deployment, troubleshooting and ADRs) do not exist yet.

20. Definition of Done

The core AI incident analysis milestone is complete when the following requirements are demonstrated.

Functional verification
A controlled Chaos Lambda failure produces an incident report.
An ALARM event is processed.
Recovery events are ignored.
Relevant evidence is collected.
Sensitive log content is redacted.
Repeated log entries are condensed.
Every hypothesis references existing evidence IDs.
Invalid evidence references are removed.
Insufficient evidence produces an appropriate result.
The report conforms to the Pydantic schema.
The model cannot execute AWS actions.
Reliability verification
Missing API credentials produce an evidence-only fallback.
Authentication errors do not cause pointless retries.
Transient errors use bounded retries.
Timeouts are handled.
Provider 5xx responses are handled.
Invalid structured output receives at most one repair attempt.
Lambda execution time budgets are respected.
Testing verification
All unit tests pass.
Ruff checks pass.
Python compilation passes.
Dependency vulnerability scanning passes.
Lambda packaging validation passes.
The golden incident snapshots pass.
Tests work without real API credentials.
CI works without external AI API calls.
Operational verification
Tracing is configured safely.
Secrets are protected.
IAM permissions follow least privilege.
Existing CI/CD remains functional.
Existing AWS resources are preserved.
Deployment verification occurs only after actual deployment.
Live AWS testing is distinguished from mocked testing.
External integration verification
Slack receives the structured incident report.
Jira creates the corresponding ticket.
Duplicate processing does not create duplicate tickets.
External integration failures are handled appropriately.

21. Engineering Documentation

The repository should gradually include the following documentation:

Document Purpose
README.md Project introduction and getting started
PROJECT_REQUIREMENTS.md Master project specification
automated-incident-triage-pipeline.md Implementation progress and technical journal (planned, not yet in the repository)
architecture.md Detailed architecture and diagrams
security.md Security model and IAM permissions
deployment.md Deployment and infrastructure instructions
ADR documents Recorded architectural decisions
troubleshooting.md Common failures and recovery procedures

Documentation must reflect the actual implementation.

Never describe a planned capability as completed or deployed.

22. Architectural Decision Records

Significant architectural decisions should be documented as ADRs.

Initial decisions to record:

Why the project uses AWS Lambda for incident processing.
Why OpenAI is the initial AI provider.
Why the AI provider is isolated behind a gateway.
Why LangGraph is used for workflow orchestration.
Why incident evidence is collected before AI analysis.
Why the model cannot execute AWS actions.
Why CDK is the planned infrastructure-as-code solution.
Why SQS and DLQs are used for reliable event processing.

Each decision should include:

Context.
Problem.
Considered alternatives.
Decision.
Consequences.

Future architectural changes should be recorded rather than silently changing the project direction.

23. Project Governance and Development Rules

The following rules apply to all development work.

Implement one file at a time.
Explain architectural decisions before implementation.
Never modify multiple files without approval.
Preserve existing working AWS resources.
Preserve existing CI/CD protections.
Never deploy AWS changes without approval.
Use Python 3.13.
Follow IAM least-privilege principles.
Never introduce real API credentials into tests.
Explain dependency changes before installation.
Use Git Bash-compatible commands.
Run tests after approved changes.
Review test results before proceeding.
Never assume implementation or deployment is complete without verification.
Check official package documentation before introducing third-party APIs.
Never sacrifice security or reliability for development speed.

Verification status must be clearly identified using appropriate terms:

Planned.
Implemented.
Configured.
Locally tested.
Mock tested.
Live AWS tested.
Deployed.
Verified.

These statuses must not be treated as interchangeable.

24. Final Project Objective

Incident Copilot should demonstrate that a cloud engineer can design, implement, test, secure and operate a practical event-driven AWS application with an AI-powered investigation workflow.

The finished project should demonstrate more than a successful API call.

It should demonstrate:

Reliable cloud event processing.
Secure evidence collection.
Evidence-grounded AI reasoning.
Typed and validated application interfaces.
Resilient provider integration.
Workflow orchestration.
Automated testing.
AI evaluation.
Observability.
CI/CD.
Infrastructure as code.
Professional engineering documentation.

The objective is to build a system that can be explained, demonstrated, tested and defended in a professional cloud engineering interview.

Core principle: Incident Copilot investigates and recommends. Humans remain responsible for operational decisions and remediation.
