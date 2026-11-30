from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from tradingagents.agents.analysts.submission import (
    bind_analyst_finalizer,
    build_analyst_update,
    finalize_observed_unavailable_news,
    personal_full_tool_prompt,
    personal_news_context,
    process_analyst_response,
    render_allowed_source_ref_catalog,
    uses_personal_deepseek_analyst_policy,
)
from tradingagents.agents.utils.agent_utils import (
    get_global_news,
    get_instrument_context_from_state,
    get_language_instruction,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
)
from tradingagents.evidence import AnalystEvidenceReport


def create_news_analyst(llm):
    finalizer = bind_analyst_finalizer(llm, "news")

    def news_analyst_node(state):
        current_date = state["trade_date"]
        reviewed_news = personal_news_context(state["company_of_interest"], current_date)
        personal_news_policy = uses_personal_deepseek_analyst_policy(llm)
        if personal_news_policy:
            result = finalize_observed_unavailable_news(
                state["messages"], state["company_of_interest"], current_date,
                reviewed_news=reviewed_news, finalizer=finalizer,
            )
            if result is not None:
                return build_analyst_update(state, result, "news_report")
        asset_type = state.get("asset_type", "stock")
        asset_label = "company" if asset_type == "stock" else "asset"
        instrument_context = get_instrument_context_from_state(state)

        data_tools = [
            get_news,
            get_global_news,
            get_macro_indicators,
            get_prediction_markets,
        ]
        tools = [*data_tools, AnalystEvidenceReport]

        system_message = personal_full_tool_prompt(
            "news",
            f"Review material {asset_label} news within the past week through the analysis date. Use dated "
            "evidence from get_news and use enabled global news, macro and prediction-market tools for "
            "relevant background. State the source coverage and any limits on corroboration.",
        ) or (
            f"You are a news researcher tasked with analyzing recent news and trends over the past week. Please write a comprehensive report of the current state of the world that is relevant for trading and macroeconomics. Use the available tools: get_news(ticker, start_date, end_date) for {asset_label}-specific news by ticker symbol, get_global_news(curr_date, look_back_days, limit) for broader macroeconomic news, get_macro_indicators(indicator, curr_date, look_back_days) to ground macro commentary in actual data from FRED (e.g. 'cpi', 'core_pce', 'unemployment', 'fed_funds_rate', '10y_treasury', 'yield_curve'), and get_prediction_markets(topic, limit) for live market-implied probabilities of forward-looking events (e.g. 'Fed rate cut', 'recession 2026', geopolitical or sector events). Provide specific, actionable insights with supporting evidence to help traders make informed decisions. For mainland China A-shares, ticker news may include source-labeled announcements, industry, sector, and policy snapshots; separate company-specific events from broad sector or policy context. When the analysis is complete, submit it through AnalystEvidenceReport: put human-readable Markdown in report_markdown and every decision-relevant factual premise in material_claims. Each claim must contain only claim_id, statement, one exact source_ref, and an exact contiguous source_quote."
            + """ Make sure to append a Markdown table at the end of the report to organize key points in the report, organized and easy to read."""
            + get_language_instruction()
        )
        system_message += (
            "\nGlobal macro news, FRED and prediction markets are macro context, not "
            "company-specific mainland evidence. No mainland insider-transactions tool "
            "is provided; do not infer insider activity or its absence."
        )
        from tradingagents.powershell_news import powershell_news_window_instruction
        system_message += '\n' + powershell_news_window_instruction(state['company_of_interest'], current_date)
        system_message += "\n\n" + render_allowed_source_ref_catalog(
            state["messages"],
            state["company_of_interest"],
            current_date,
        )

        if reviewed_news:
            system_message += "\n\n" + reviewed_news.prompt

        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "You are a helpful AI assistant, collaborating with other assistants."
                    " Use the provided tools to progress towards answering the question."
                    " If you are unable to fully answer, that's OK; another assistant with different tools"
                    " will help where you left off. Execute what you can to make progress."
                    " You have access to the following tools: {tool_names}."
                    " Today's date is {current_date}; treat it as 'now' for all analysis and tool-call date ranges. {instrument_context}\n"
                    "{system_message}",
                ),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )

        prompt = prompt.partial(system_message=system_message)
        prompt = prompt.partial(
            tool_names=", ".join(
                [tool.name for tool in data_tools]
                + [AnalystEvidenceReport.__name__]
            )
        )
        prompt = prompt.partial(current_date=current_date)
        prompt = prompt.partial(instrument_context=instrument_context)

        chain = prompt | llm.bind_tools(tools)
        response = chain.invoke(state["messages"])
        result = process_analyst_response(
            response,
            finalizer=finalizer,
            analyst="news",
            ticker=state["company_of_interest"],
            trade_date=current_date,
            messages=state["messages"],
            auxiliary_context=reviewed_news.prompt if reviewed_news else "",
            personal_news_policy=personal_news_policy,
        )
        return build_analyst_update(state, result, "news_report")

    return news_analyst_node
