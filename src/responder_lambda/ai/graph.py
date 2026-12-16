from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from responder_lambda.ai.nodes import (
    analyze_node,
    collect_evidence_node,
    validate_node,
)
from responder_lambda.ai.provider import get_chat_model
from responder_lambda.ai.state import IncidentAnalysisState
from responder_lambda.config import AIProviderConfig, EvidenceConfig

# The workflow is linear (three nodes). This hard cap guarantees that a future
# routing mistake can never become an unbounded investigation loop.
MAX_GRAPH_STEPS = 10


def route_after_collection(state: IncidentAnalysisState) -> str:
    """Stop early for events that must not start an investigation."""

    evidence_bundle = state.get("evidence_bundle") or {}

    return "end" if evidence_bundle.get("ignored") else "analyze"


def build_graph(
    *,
    model: BaseChatModel | None = None,
    cloudwatch_client: Any = None,
    logs_client: Any = None,
    evidence_config: EvidenceConfig | None = None,
):
    """Assemble the incident analysis workflow.

    Dependencies are bound with closures rather than functools.partial.
    LangGraph treats a node parameter named "config" as its own run
    configuration: it overwrites the value when the parameter is unannotated
    and warns when it has a different type, as our EvidenceConfig does.
    Closures keep that name out of LangGraph's view entirely.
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

        # Created lazily so recovery events never need an API key.
        if chat_model is None:
            chat_model = get_chat_model(AIProviderConfig())

        return analyze_node(state, model=chat_model)

    graph = StateGraph(IncidentAnalysisState)

    graph.add_node("collect_evidence", collect)
    graph.add_node("analyze", analyze)
    graph.add_node("validate", validate_node)

    graph.add_edge(START, "collect_evidence")
    graph.add_conditional_edges(
        "collect_evidence",
        route_after_collection,
        {"analyze": "analyze", "end": END},
    )
    graph.add_edge("analyze", "validate")
    graph.add_edge("validate", END)

    return graph.compile()


def analyze_alarm(
    event: dict,
    *,
    model: BaseChatModel | None = None,
    cloudwatch_client: Any = None,
    logs_client: Any = None,
    evidence_config: EvidenceConfig | None = None,
) -> dict:
    """Investigate one CloudWatch alarm event and return the final state.

    Evidence collection errors propagate so the caller can let SQS retry.
    Analysis and validation failures are reported in the returned "error"
    field. Turning those into an evidence-only fallback is a later phase.
    """

    graph = build_graph(
        model=model,
        cloudwatch_client=cloudwatch_client,
        logs_client=logs_client,
        evidence_config=evidence_config,
    )

    return graph.invoke(
        {"event": event},
        config={"recursion_limit": MAX_GRAPH_STEPS},
    )
