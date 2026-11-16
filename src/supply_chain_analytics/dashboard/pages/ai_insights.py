"""Pure chatbot interface for conversational logistics decision-support."""

from __future__ import annotations

from uuid import uuid4

import streamlit as st

from supply_chain_analytics.chatbot.contracts import FindingLabel
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.interpreter import InterpretationError
from supply_chain_analytics.dashboard import ai_adapter, chat_adapter, queries
from supply_chain_analytics.dashboard.components import render_page_header
from supply_chain_analytics.kpi.metadata import META


render_page_header("AI Insights", "Conversational supply chain analytics.")

try:
    run_id = ai_adapter.eligible_run_id()
except Exception as exc:
    queries.log_query_failure("ai_eligible_run", exc)
    st.error("The eligible analytical run could not be loaded. Try refreshing the dashboard.")
    st.stop()

if run_id is None:
    st.info("No analytically ready run is available. Complete an ingestion and loading run first.")
    st.stop()

st.session_state["ai_selected_run_id"] = run_id
context: SessionContext = st.session_state.setdefault("chatbot_m2_context", SessionContext())

for index, turn in enumerate(context.turns):
    user_q = context.question_texts[index] if index < len(context.question_texts) else None
    if user_q:
        with st.chat_message("user"):
            st.write(user_q)
    with st.chat_message("assistant"):
        st.write(turn.message)
        if turn.evidence is not None:
            if turn.evidence.items:
                for item in turn.evidence.items:
                    metric_label = META.get(item.metric_name, (item.metric_name,))[0]
                    val_str = f"{item.calculated_value} {item.unit}" if item.calculated_value is not None else "Unavailable"
                    st.markdown(f"**{metric_label}**: {val_str}")
                    if item.limitations:
                        for limit in item.limitations:
                            st.caption(f"Note: {limit.description}")
            if turn.evidence.comparison:
                rec = turn.evidence.recommendation
                if rec:
                    st.markdown(f"**Recommendation**: {rec.status.replace('_', ' ').title()}")
                    if rec.carriers:
                        st.markdown(f"**Carriers**: {', '.join(rec.carriers)}")
                    if rec.reasons:
                        for r in rec.reasons:
                            st.markdown(f"- {r}")
                for m in turn.evidence.comparison:
                    kpi_label = META.get(m.key, (m.key,))[0]
                    val = f"{m.standardized} {m.unit}" if m.standardized is not None else (f"{m.raw} {m.unit}" if m.raw is not None else "Unavailable")
                    st.markdown(f"• **{m.carrier_id}** — {kpi_label}: {val}")
            if turn.evidence.findings:
                facts = [f for f in turn.evidence.findings if f.label == FindingLabel.FACT]
                hypos = [f for f in turn.evidence.findings if f.label == FindingLabel.HYPOTHESIS]
                if facts:
                    st.markdown("**Key Verified Facts:**")
                    for fact in facts:
                        st.markdown(f"- {fact.summary}")
                if hypos:
                    st.markdown("**Possible Contributing Factors:**")
                    for hypo in hypos:
                        st.markdown(f"- {hypo.summary}")
            if turn.evidence.actions:
                st.markdown("**Recommended Actions:**")
                for act in turn.evidence.actions:
                    st.markdown(f"- **{act.observed_issue}**: {act.suggested_investigation} *(Accountable: {act.accountable_role}, Follow-up: {act.follow_up_kpi})*")

question = st.chat_input("Ask a supply chain question")
if question:
    with st.chat_message("user"):
        st.write(question)
    try:
        service = chat_adapter.session_conversation(st.session_state)
        with st.spinner("Analyzing..."):
            response = service.submit(question, str(uuid4()), context)
    except InterpretationError as exc:
        st.warning(str(exc))
    except Exception as exc:
        queries.log_query_failure("chatbot_submit", exc)
        st.error("The question could not be processed. Analytical data is unchanged.")
    else:
        st.rerun()
