# Hermes to AI Trade Desk MCP workflow

The trading-analyst Hermes profile can run the analysis pipeline through the
Trading Bot Data MCP on port 8765.

## Ordered calls

1. Call run_stock_market_screener with anchor_date="2026-12-18".
2. Check anchor_message, latest_available_date, and ready_count.
3. Call send_stock_scan_to_ai_trade_desk with the returned source_scan_id.
4. Call get_ai_trade_desk_review_queue.
5. Use Trading Bot Data MCP and Strategy Scanner MCP for current evidence.
6. Call publish_hermes_trade_desk_review with one JSON object per card.

The publish call stores the Hermes analysis and preserves the human workflow
status. The Dashboard derives the analytical board column from the saved
verdict. Human actions remain responsible for readiness, rejection, and Paper
order placement.

Each review object must contain these fields.

    proposal_id
    revision
    review_result
    rating
    ai_reasoning
    strengths
    weaknesses
    risk_observations

Allowed review_result values are AI_APPROVED, AI_REJECTED, and
HUMAN_REVIEW_REQUIRED.

The MCP workflow does not create approvals, execution intents, or orders.
