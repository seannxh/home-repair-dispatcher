"""Turns what the agent really did into plain words for the steps panel. Nothing here is guessed: every line
comes from a model call or a tool that ran, and the raw input and result travel with it."""
from __future__ import annotations

DOING = {
    "ask_model": "Deciding what to do next",
    "get_price_range": "Looking up the price",
    "find_pros": "Finding open plumbers",
    "propose_visit": "Holding a visit",
    "flag_emergency": "Raising a safety alert",
    "not_home_repair": "Turning down something that isn't a home repair",
}


def describe(number: int, tool: str, given: dict, result: dict | None = None, failed: bool = False) -> dict:
    """One line for the panel. With no result yet, the step is still running."""
    state = "working" if result is None else "refused" if failed else "done"
    return {"number": number, "tool": tool, "title": DOING.get(tool, tool), "state": state,
            "summary": _summary(tool, result, failed) if result is not None else "", "given": given, "result": result}


def _summary(tool: str, result: dict, failed: bool) -> str:
    if failed:
        return f"Our server said no: {result['error']}"
    if tool == "ask_model":
        return "Next: " + ", then ".join(DOING.get(t, t).lower() for t in result["next"]) if result["next"] else "Ready to answer"
    if tool == "get_price_range":
        return f"{result['job']}: {result['rough_price']}" + ("" if result["can_book"] else ". This trade can't be booked yet")
    if tool == "find_pros":
        many = len(result["pros"])
        return f"{many} plumber{'' if many == 1 else 's'} open. First opening: {result['first_opening']}"
    if tool == "propose_visit":
        return f"{result['pro']}, {result['starts']}. Not booked until you confirm"
    if tool == "flag_emergency":
        return "Showed the fixed safety steps and blocked visits in this chat"
    return "No tool can help with this one"
