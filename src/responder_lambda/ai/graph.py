import random
import time
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from responder_lambda.ai.budget import TimeBudget
from responder_lambda.ai.nodes import (
    analyze_node,
    collect_evidence_node,
    finalize_node,
    validate_node,
)
from responder_lambda.ai.openai_key import with_openai_api_key
from responder_lambda.ai.provider import ProviderConfigurationError, get_chat_model
from responder_lambda.ai.resilience import FAILURE_NOT_CONFIGURED, RetryPolicy
from responder_lambda.ai.state import IncidentAnalysisState
from responder_lambda.ai.trace import (
    build_start_metadata,
    record_outcome,
    tracing_scope,
)
from responder_lambda.config import AIProviderConfig, EvidenceConfig

# The workflow is linear (four nodes). This hard cap guarantees that a future
# routing mistake can never become an unbounded investigation loop.
MAX_GRAPH_STEPS = 10


def route_after_collection(state: IncidentAnalysisState) -> str:
    """Stop early for events that must not start an investigation."""

    evidence_bundle = state.get("evidence_bundle") or {}

    return "end" if evidence_bundle.get("ignored") else "analyze"


def build_retry_policy(config: AIProviderConfig) -> RetryPolicy:
    """Turn validated settings into the policy used by the retry loop."""

    return RetryPolicy(
        max_attempts=config.max_attempts,
        base_delay_seconds=config.retry_base_delay_seconds,
        max_delay_seconds=config.retry_max_delay_seconds,
        attempt_timeout_seconds=config.attempt_timeout_seconds,
        min_attempt_seconds=config.min_attempt_seconds,
    )


def build_graph(
    *,
    model: BaseChatModel | None = None,
    cloudwatch_client: Any = None,
    logs_client: Any = None,
    evidence_config: EvidenceConfig | None = None,
    context: Any = None,
    budget: TimeBudget | None = None,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
):
    """Assemble the incident analysis workflow.

    Dependencies are bound with closures rather than functools.partial.
    LangGraph treats a node parameter named "config" as its own run
    configuration: it overwrites the value when the parameter is unannotated
    and warns when it has a different type, as our EvidenceConfig does.
    Closures keep that name out of LangGraph's view entirely.

    The time budget comes from the Lambda context (or an explicit budget) and is
    read when analysis starts, so time spent collecting evidence is already
    counted. With neither, the budget is unbounded.
    """

    chat_model = model

    def collect(state: IncidentAnalysisState) -> dict:
        return collect_evidence_node(
            state,
            cloudwatch_client=cloudwatch_client,
            logs_client=logs_client,
            config=evidence_config,
        )

    def analyze(state: IncidentAnalysisState) -> dict:
        nonlocal chat_model

        # Settings and the model are created lazily so recovery events never need
        # an API key. Any setup problem becomes a fallback report, not a crash.
        try:
            ai_config = AIProviderConfig()

            if chat_model is None:
                chat_model = get_chat_model(with_openai_api_key(ai_config))

            run_budget = budget or TimeBudget.from_lambda_context(
                context,
                reserve_seconds=ai_config.fallback_reserve_seconds,
            )
            policy = build_retry_policy(ai_config)

        # Deliberate failure boundary. Only the exception type is recorded,
        # because messages can echo configuration values.
        except Exception as error:  # noqa: BLE001
            if isinstance(error, ProviderConfigurationError):
                code = FAILURE_NOT_CONFIGURED
            else:
                code = f"CONFIG_INVALID:{type(error).__name__}"

            return {"incident_report": None, "error": f"ANALYSIS_FAILED:{code}"}

        return analyze_node(
            state,
            model=chat_model,
            policy=policy,
            budget=run_budget,
            sleep=sleep,
            jitter=jitter,
        )

    def finalize(state: IncidentAnalysisState) -> dict:
        result = finalize_node(state)

        # Safe outcome metadata for the trace. A no-op when tracing is off.
        record_outcome({**state, **result})

        return result

    graph = StateGraph(IncidentAnalysisState)

    graph.add_node("collect_evidence", collect)
    graph.add_node("analyze", analyze)
    graph.add_node("validate", validate_node)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "collect_evidence")
    graph.add_conditional_edges(
        "collect_evidence",
        route_after_collection,
        {"analyze": "analyze", "end": END},
    )
    graph.add_edge("analyze", "validate")
    graph.add_edge("validate", "finalize")
    graph.add_edge("finalize", END)

    return graph.compile()


def analyze_alarm(
    event: dict,
    *,
    model: BaseChatModel | None = None,
    cloudwatch_client: Any = None,
    logs_client: Any = None,
    evidence_config: EvidenceConfig | None = None,
    context: Any = None,
    budget: TimeBudget | None = None,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
    tracing_client_factory: Callable[..., Any] | None = None,
) -> dict:
    """Investigate one CloudWatch alarm event and return the final state.

    Evidence collection errors propagate so the caller can let SQS retry.
    Any analysis or validation failure, including a missing API key, produces
    an evidence-only fallback report. The state's "analysis_mode" says which
    kind of report it is and "error" keeps the safe failure code.

    Tracing is off unless INCIDENT_TRACING is "true". When on, LangSmith gets
    allowlisted metadata only: all inputs and outputs are hidden.
    """

    graph = build_graph(
        model=model,
        cloudwatch_client=cloudwatch_client,
        logs_client=logs_client,
        evidence_config=evidence_config,
        context=context,
        budget=budget,
        sleep=sleep,
        jitter=jitter,
    )

    try:
        ai_config = AIProviderConfig()
        provider, model_name = ai_config.provider, ai_config.model
    # Invalid settings are reported by the analyze step as a fallback. Tracing
    # metadata must never be the reason a run fails.
    except Exception:  # noqa: BLE001
        provider, model_name = None, None

    with tracing_scope(
        build_start_metadata(event, provider=provider, model=model_name),
        client_factory=tracing_client_factory,
    ):
        return graph.invoke(
            {"event": event},
            config={"recursion_limit": MAX_GRAPH_STEPS},
        )
