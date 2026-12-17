"""IncidentLens CLI runner for running traced incident triage from the terminal.

Examples:
    python run_cli.py --incident db_pool_exhaustion --mode buggy --followup
    python run_cli.py --incident db_pool_exhaustion --mode fixed --followup
    python run_cli.py --incident bad_deploy_regex --mode both
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from dotenv import load_dotenv

from incidentlens.agent import detect_llm_provider, get_model_name, run_followup, run_triage
from incidentlens.fixtures import INCIDENTS
from incidentlens.tracing import flush_sentry, init_sentry


DEFAULT_FOLLOWUP_MESSAGE = (
    "Draft a concise Slack #incidents update and step-by-step rollback checklist "
    "based on this triage."
)


def _print_result(title: str, result: dict[str, Any]) -> None:
    m = result["metrics"]
    sep = "=" * 72
    print(f"\n{sep}")
    print(f"  {title}")
    print(sep)
    print(f"  Incident ID     : {result['incident_id']}")
    print(f"  Mode            : {result['mode']}")
    print(f"  Conversation ID : {result['conversation_id']}")
    print(f"  Sentry Trace ID : {result['trace_id']}")
    print("-" * 72)
    print(
        f"  {'Latency (ms)':<16} {'Input Tok':<12} {'Output Tok':<12} "
        f"{'Tools':<8} {'Turns':<8} {'Est. Cost':<10}"
    )
    print(
        f"  {m['latency_ms']:<16.1f} {m['input_tokens']:<12d} {m['output_tokens']:<12d} "
        f"{m['tool_calls']:<8d} {m['llm_turns']:<8d} ${m['est_cost_usd']:<9.6f}"
    )

    if result["tool_trace"]:
        print("-" * 72)
        print("  Tool Call Timeline:")
        for step in result["tool_trace"]:
            print(
                f"    [Turn {step['turn']}] {step['tool']}({step['args']}) "
                f"-> {step['duration_ms']}ms"
            )

    print("-" * 72)
    print("  Report:\n")
    print(result["report"])
    print(sep)


def _print_comparison(buggy: dict[str, Any], fixed: dict[str, Any]) -> None:
    bm, fm = buggy["metrics"], fixed["metrics"]
    print("\n" + "#" * 72)
    print("  SIDE-BY-SIDE COMPARISON: Buggy v1 vs. Optimized v2")
    print("#" * 72)
    print(f"  {'Metric':<20} {'Buggy v1':<16} {'Optimized v2':<16} {'Delta':<16}")
    print("  " + "-" * 68)

    def _pct(old: float, new: float) -> str:
        if old <= 0:
            return "n/a"
        delta = ((new - old) / old) * 100.0
        return f"{delta:+.1f}%"

    rows = [
        ("Latency (ms)", f"{bm['latency_ms']:.1f}", f"{fm['latency_ms']:.1f}", _pct(bm["latency_ms"], fm["latency_ms"])),
        ("Input Tokens", str(bm["input_tokens"]), str(fm["input_tokens"]), _pct(bm["input_tokens"], fm["input_tokens"])),
        ("Output Tokens", str(bm["output_tokens"]), str(fm["output_tokens"]), _pct(bm["output_tokens"], fm["output_tokens"])),
        ("Tool Calls", str(bm["tool_calls"]), str(fm["tool_calls"]), _pct(bm["tool_calls"], fm["tool_calls"])),
        ("LLM Turns", str(bm["llm_turns"]), str(fm["llm_turns"]), _pct(bm["llm_turns"], fm["llm_turns"])),
        ("Est. Cost (USD)", f"${bm['est_cost_usd']:.6f}", f"${fm['est_cost_usd']:.6f}", _pct(bm["est_cost_usd"], fm["est_cost_usd"])),
    ]
    for label, v1, v2, delta in rows:
        print(f"  {label:<20} {v1:<16} {v2:<16} {delta:<16}")
    print("#" * 72)


async def _main_async(args: argparse.Namespace) -> int:
    load_dotenv()
    sentry_active = init_sentry()
    provider = detect_llm_provider()
    model = get_model_name(provider)

    print(
        f"IncidentLens CLI | Provider: {provider} ({model}) | "
        f"Sentry: {'ENABLED' if sentry_active else 'DISABLED (set SENTRY_DSN)'}"
    )

    try:
        if args.mode == "both":
            buggy_res = await run_triage(args.incident, mode="buggy")
            _print_result("TRIAGE RESULT (BUGGY v1)", buggy_res)
            fixed_res = await run_triage(args.incident, mode="fixed")
            _print_result("TRIAGE RESULT (OPTIMIZED v2)", fixed_res)
            _print_comparison(buggy_res, fixed_res)
            last_res = fixed_res
        else:
            last_res = await run_triage(
                args.incident,
                mode=args.mode,
                conversation_id=args.conversation_id,
            )
            _print_result(f"TRIAGE RESULT ({args.mode.upper()})", last_res)

        if args.followup:
            followup_res = await run_followup(
                conversation_id=last_res["conversation_id"],
                message=args.followup_message,
                mode=last_res["mode"],
                prior_summary=last_res["report"],
            )
            _print_result("FOLLOW-UP TURN (SAME CONVERSATION_ID)", followup_res)
    finally:
        flush_sentry(timeout=10)

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="IncidentLens: Sentry-Traced SRE Incident Triage Agent CLI"
    )
    parser.add_argument(
        "--incident",
        choices=list(INCIDENTS.keys()),
        default="db_pool_exhaustion",
        help="Incident scenario ID to investigate.",
    )
    parser.add_argument(
        "--mode",
        choices=["buggy", "fixed", "both"],
        default="buggy",
        help="Agent mode: buggy (v1 regressions), fixed (v2 optimized), or both.",
    )
    parser.add_argument(
        "--conversation-id",
        default=None,
        help="Optional conversation ID to reuse across runs.",
    )
    parser.add_argument(
        "--followup",
        action="store_true",
        help="Run a follow-up turn reusing the same conversation_id.",
    )
    parser.add_argument(
        "--followup-message",
        default=DEFAULT_FOLLOWUP_MESSAGE,
        help="Custom follow-up prompt when --followup is enabled.",
    )
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    return asyncio.run(_main_async(args))


if __name__ == "__main__":
    sys.exit(main())
