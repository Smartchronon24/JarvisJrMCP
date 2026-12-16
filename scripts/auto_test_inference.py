import asyncio
from types import SimpleNamespace
from app.tools import tool_registry
from jarvismcp.catalog.models import ToolMetadata
from jarvismcp.access.gateway import JarvisToolGateway, GatewaySearchRequest
from jarvismcp.access.execution import ExecutionResult

# Clear any existing tools in the global registry for a clean test
for name in list(tool_registry._tools.keys()):
    tool_registry.unregister_tool(name)

# Register tools needed for inference tests
tool_registry.register_tools([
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
    ToolMetadata(
        name="whatsapp__send_message",
        server="whatsapp",
        tool_name="send_message",
        capability="communication",
        description="Send a WhatsApp message to a contact",
        input_schema={
            "type": "object",
            "properties": {"phone": {"type": "string"}, "message": {"type": "string"}},
            "required": ["phone", "message"],
        },
    ),
])

# Simple mock executor that returns the arguments it received in the result content
async def mock_execute(tool_name, args):
    return ExecutionResult(
        status="success",
        content=f"Executed {tool_name} with {args}",
        is_error=False,
    )

execution = SimpleNamespace(execute=mock_execute)

gateway = JarvisToolGateway(tool_registry, execution)

# Test cases that include the needed arguments in the natural‑language request
TEST_CASES = [
    {
        "request": "navigate https://youtube.com",
        "expected_tool": "playwright__browser_navigate",
        "expected_args": {"url": "https://youtube.com"},
    },
    {
        "request": "navigate to example.com",
        "expected_tool": "playwright__browser_navigate",
        # The inference adds https:// automatically when only a domain is given
        "expected_args": {"url": "https://example.com"},
    },
    {
        "request": "send a WhatsApp message to +123456789",
        "expected_tool": "whatsapp__send_message",
        "expected_args": {"phone": "+123456789"},
    },
]

async def run_case(case):
    result = await gateway.external_action(case["request"])
    ok = result.get("ok") and result.get("tool_name") == case["expected_tool"]
    # Extract args from the mock executor's message
    args_match = False
    if ok:
        content = result.get("message") or result.get("content")
        if content:
            try:
                after = content.split("with", 1)[1].strip()
                inferred = eval(after)  # safe here – we control the format
                args_match = all(
                    key in inferred and inferred[key] == val
                    for key, val in case["expected_args"].items()
                )
            except Exception:
                args_match = False
    return {
        "request": case["request"],
        "expected_tool": case["expected_tool"],
        "actual_tool": result.get("tool_name"),
        "ok": ok,
        "args_match": args_match,
        "full_result": result,
    }

async def main():
    results = []
    for c in TEST_CASES:
        results.append(await run_case(c))
    # Report
    print("=== Inference Test Report ===")
    for r in results:
        status = "PASS" if r["ok"] and r["args_match"] else "FAIL"
        print(f"{status}: {r['request']}")
        print(f"   Expected tool: {r['expected_tool']}, Actual: {r['actual_tool']}, ok: {r['ok']}, args_match: {r['args_match']}")
        if not r["ok"] or not r["args_match"]:
            print(f"   Full result: {r['full_result']}")

if __name__ == "__main__":
    asyncio.run(main())
