"""Session policy wrapper that lets the dashboard drive the LangGraph agent harness.

Mirrors the ConversationService session rules (turn cap, token budget, duplicate
turn ids) so the UI contract is unchanged. The question text is kept only in the
UI session context and is never logged.
"""
from __future__ import annotations

from supply_chain_analytics.chatbot.conversation import MAX_TURNS, RESERVE_PER_TURN, SESSION_TOKEN_BUDGET
from supply_chain_analytics.chatbot.harness import ChatbotHarness, HarnessRequest
from supply_chain_analytics.chatbot.intent import ConversationResponse, SessionContext


class HarnessConversationService:
    def __init__(self, harness: ChatbotHarness, *, max_turns: int = MAX_TURNS,
                 token_budget: int = SESSION_TOKEN_BUDGET, max_question_length: int | None = None) -> None:
        self.harness = harness
        self.max_turns = max_turns
        self.token_budget = token_budget
        self.max_question_length = (harness.settings.chatbot_max_question_length
                                    if max_question_length is None else max_question_length)

    def submit(self, question: str, turn_id: str, context: SessionContext) -> ConversationResponse:
        if turn_id in context.submitted_ids:
            return context.responses_by_id[turn_id]
        if not question.strip() or len(question) > self.max_question_length:
            return ConversationResponse(
                f"Enter a question of at most {self.max_question_length} characters.", clarification=True)
        if len(context.turns) >= self.max_turns:
            return ConversationResponse("Session turn limit reached. Local KPI controls remain available.",
                                        clarification=True)
        if context.tokens_reserved + RESERVE_PER_TURN > self.token_budget:
            return ConversationResponse("Session token budget reached. Local KPI controls remain available.",
                                        clarification=True)

        try:
            result = self.harness.run_turn(HarnessRequest(
                user_question=question, turn_id=turn_id, session_context=context))
        except BaseException:
            # An unknown billable amount must stop later provider calls.
            context.tokens_reserved = max(context.tokens_reserved, self.token_budget)
            raise

        context.physical_attempts += result.llm_call_count
        if result.token_usage_known:
            if result.audit_record is not None:
                context.tokens_reserved += result.audit_record.token_usage.total_tokens
            else:
                context.tokens_reserved += result.tokens_used
        else:
            context.tokens_reserved = max(context.tokens_reserved, self.token_budget)

        response = ConversationResponse(message=result.rendered_text, clarification=result.is_clarification)
        context.submitted_ids.add(turn_id)
        context.turns.append(response)
        context.question_texts.append(question)
        context.responses_by_id[turn_id] = response
        return response
