import asyncio
from types import SimpleNamespace
from app.tools import tool_registry
from jarvismcp.catalog.models import ToolMetadata
from jarvismcp.access.gateway import JarvisToolGateway, GatewaySearchRequest
from jarvismcp.access.execution import ExecutionResult

# Define a set of representative tools for each server/capability present in the repo.
# These are mock tools used for testing the registry and gateway logic.
TOOL_DEFINITIONS = [
    # memory server
    ToolMetadata(
        name="memory__get_memory",
        server="memory",
        tool_name="get_memory",
        capability="memory",
        description="Retrieve a memory entry by key",
        input_schema={
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
        },
    ),
    # filesystem server
    ToolMetadata(
        name="filesystem__read_file",
        server="filesystem",
        tool_name="read_file",
        capability="filesystem",
        description="Read a file from the filesystem",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    ),
    # playwright server
    ToolMetadata(
        name="playwright__browser_navigate",
        server="playwright",
        tool_name="browser_navigate",
        capability="browser",
        description="Navigate a browser to a URL",
        input_schema={
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    ),
    # exa server
    ToolMetadata(
        name="exa__search",
        server="exa",
        tool_name="search",
        capability="web_research",
        description="Web search using Exa",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    ),
    # tavily server
    ToolMetadata(
        name="tavily__search",
        server="tavily",
        tool_name="search",
        capability="web_research",
        description="Web search using Tavily",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    ),
    # firecrawl server
    ToolMetadata(
        name="firecrawl__scrape",
        server="firecrawl",
        tool_name="scrape",
        capability="web_research",
        description="Scrape a web page into markdown",
        input_schema={
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    ),
    # whatsapp server
    ToolMetadata(
        name="whatsapp__send_message",
        server="whatsapp",
        tool_name="send_message",
        capability="communication",
        description="Send a WhatsApp message to a contact",
        input_schema={
            "type": "object",
            "properties": {"recipient": {"type": "string"}, "message": {"type": "string"}},
            "required": ["recipient", "message"],
        },
    ),
    # terminal server
    ToolMetadata(
        name="terminal__run_command",
        server="terminal",
        tool_name="run_command",
        capability="terminal",
        description="Execute a shell command and return its output",
        input_schema={
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    ),
]

# Register all mock tools into the global registry (clearing any existing entries first).
# In a real run the registry may already contain tools; we replace them for a clean test.
for name in list(tool_registry._tools.keys()):
    tool_registry.unregister_tool(name)
for meta in TOOL_DEFINITIONS:
    tool_registry.register_tool(meta)

# Mock execution gateway – simply echo back the arguments for verification.
async def mock_execute(tool_name, args):
    # Simulate a successful execution returning the arguments as a string.
    return ExecutionResult(status="success", content=f"Executed {tool_name} with {args}", is_error=False)

execution = SimpleNamespace(execute=mock_execute)

gateway = JarvisToolGateway(tool_registry, execution)

# Define test cases: a natural language request that should select a tool.
TEST_CASES = [
    {"request": "retrieve memory key user_profile", "expected_tool": "memory__get_memory", "expected_args": {"key": "user_profile"}},
    {"request": "read file C:/temp/data.txt", "expected_tool": "filesystem__read_file", "expected_args": {"path": "C:/temp/data.txt"}},
    {"request": "open youtube", "expected_tool": "playwright__browser_navigate", "expected_args": {"url": "https://youtube.com"}},
    {"request": "search the web for cats", "expected_tool": "exa__search", "expected_args": {"query": "cats"}},
    {"request": "search the web using tavily for latest news", "expected_tool": "tavily__search", "expected_args": {"query": "latest news"}},
    {"request": "scrape https://example.com", "expected_tool": "firecrawl__scrape", "expected_args": {"url": "https://example.com"}},
    {"request": "send a WhatsApp message to +123456789 saying hello", "expected_tool": "whatsapp__send_message", "expected_args": {"recipient": "+123456789", "message": "hello"}},
    {"request": "run command echo hello", "expected_tool": "terminal__run_command", "expected_args": {"command": "echo hello"}},
]

summary = {
    "total": len(TEST_CASES),
    "passed": 0,
    "failed": 0,
    "details": [],
}

async def run_test_case(case):
    req = case["request"]
    exp_tool = case["expected_tool"]
    exp_args = case["expected_args"]
    # Perform external_action, which includes discovery + selection + argument inference.
    result = await gateway.external_action(req)
    ok = result.get("ok") and result.get("tool_name") == exp_tool
    # Verify inferred arguments when present.
    # The external_action returns the raw ExecutionResult content; we cannot directly see args.
    # However, our mock_execute returns a string containing the args dict; we can parse it.
    arg_match = False
    if ok:
        content = result.get("message") or result.get("content")
        if content:
            # Expected format: "Executed <tool_name> with <args>"
            try:
                # Extract the args representation after 'with '
                after = content.split("with", 1)[1].strip()
                # Evaluate literal dict (unsafe in real code, but safe here because we control format)
                inferred = eval(after)  # noqa: EVAL
                # Simple check: all expected keys present and values match (or contain expected substring).
                arg_match = all(
                    key in inferred and (
                        expected == inferred[key] or 
                        (isinstance(expected, str) and expected in str(inferred[key]))
                    )
                    for key, expected in exp_args.items()
                )
            except Exception:
                arg_match = False
    passed = ok and arg_match
    return {
        "request": req,
        "expected_tool": exp_tool,
        "actual_tool": result.get("tool_name"),
        "ok": result.get("ok"),
        "arg_match": arg_match,
        "passed": passed,
        "result": result,
    }

async def main():
    for case in TEST_CASES:
        res = await run_test_case(case)
        if res["passed"]:
            summary["passed"] += 1
        else:
            summary["failed"] += 1
        summary["details"].append(res)
    # Print human‑readable report (ASCII safe)
    print("=== Automatic MCP Tool Test Report ===")
    print(f"Total test cases: {summary['total']}")
    print(f"Passed: {summary['passed']}")
    print(f"Failed: {summary['failed']}")
    for d in summary["details"]:
        status = "PASS" if d["passed"] else "FAIL"
        print(f"{status} Request: {d['request']}")
        print(f"   Expected tool: {d['expected_tool']}, Actual: {d['actual_tool']}, ok: {d['ok']}, args match: {d['arg_match']}")
        if not d["passed"]:
            print(f"   Full result: {d['result']}")
    # Suggest improvements based on failures
    if summary["failed"]:
        print("\nImprovement suggestions:")
        for d in summary["details"]:
            if not d["passed"]:
                if not d["ok"]:
                    print(f"- Tool selection failed for request '{d['request']}'. Verify description and synonyms in discovery.")
                elif not d["arg_match"]:
                    print(f"- Argument inference failed for '{d['request']}'. Add explicit patterns or improve _infer_arguments logic.")
    else:
        print("All tools behaved as expected. No immediate improvements needed.")

    if summary["failed"]:
        print("\nImprovements suggestions:")
        for d in summary["details"]:
            if not d["passed"]:
                if not d["ok"]:
                    print(f"- Tool selection failed for request '{d['request']}'. Verify description and synonyms in discovery.")
                elif not d["arg_match"]:
                    print(f"- Argument inference failed for '{d['request']}'. Add explicit patterns or improve _infer_arguments logic.")
    else:
        print("All tools behaved as expected. No immediate improvements needed.")

if __name__ == "__main__":
    asyncio.run(main())
