"""
Demo script for testing JarvisMCP's tool discovery and external_action.

Steps to run:
1️⃣ Activate the project's virtual environment:
   `\.\JarvisVenv\Scripts\activate`
2️⃣ Install the required Python packages (once):
   `pip install -r requirements.txt`
3️⃣ Run the script:
   `python -m scripts.demo_jarvis_mcp_search`

The script registers a couple of sample tools in a temporary ToolRegistry, creates a mock execution gateway, and then:
* Searches for tools matching a natural‑language query.
* Calls `external_action` with a request that includes a phone number, showing how the gateway infers arguments.

You can edit the `registry.register_tools([...])` block to add real MCP‑discovered tools or change the queries.
"""

import asyncio
from types import SimpleNamespace

# Import core Jarvis classes
from jarvismcp.access.gateway import JarvisToolGateway, GatewaySearchRequest
from jarvismcp.catalog.registry import ToolRegistry
from jarvismcp.access.execution import ExecutionResult
from jarvismcp.catalog.models import ToolMetadata


async def interactive_demo():
    # ---------------------------------------------------------------------
    # 1️⃣ Build a tiny registry with a few example tools.
    # ---------------------------------------------------------------------
    registry = ToolRegistry()
    registry.register_tools(
        [
            ToolMetadata(
                name="whatsapp__send_message",
                server="whatsapp",
                tool_name="send_message",
                capability="communication",
                description="Send a WhatsApp message to a contact",
                input_schema={
                    "type": "object",
                    "properties": {"recipient": {"type": "string"}},
                    "required": ["recipient"],
                },
            ),
            ToolMetadata(
                name="filesystem__read_file",
                server="filesystem",
                tool_name="read_file",
                capability="filesystem",
                description="Read a file",
                input_schema={"type": "object", "properties": {}},
            ),
            ToolMetadata(
                name="playwright__browser_navigate",
                server="playwright",
                tool_name="browser_navigate",
                capability="browser",
                description="Open a URL in a browser (e.g., open YouTube, Chrome)",
                input_schema={
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                },
            ),
        ]
    )

    # ---------------------------------------------------------------------
    # 2️⃣ Mock an execution gateway – it simply returns a success result.
    # ---------------------------------------------------------------------
    async def mock_execute(tool_name, args):
        # In a real setup this would call the actual MCP server.
        return ExecutionResult(status="success", content="executed", is_error=False)

    execution = SimpleNamespace(execute=mock_execute)

    # ---------------------------------------------------------------------
    # 3️⃣ Create the public gateway façade.
    # ---------------------------------------------------------------------
    gateway = JarvisToolGateway(registry, execution)

    # ---------------------------------------------------------------------
    # Interactive loop – ask the user for a request, search, and optionally execute.
    # ---------------------------------------------------------------------
    print("JarvisMCP interactive demo – type a request and press Enter. Type 'quit' or 'exit' to stop.")
    while True:
        user_input = input("\nYour request: ").strip()
        if user_input.lower() in {"quit", "exit"}:
            print("Exiting demo.")
            break
        if not user_input:
            continue

        # ---- Search for matching tools ----
        search_req = GatewaySearchRequest(query=user_input)
        search_res = gateway.search(search_req)
        if not search_res.tools:
            print("No matching tools found.")
        else:
            print("\n--- Matching tools ---")
            for tool in search_res.tools:
                params = ", ".join(tool["parameter_names"]) if tool["parameter_names"] else "none"
                print(f"- {tool['name']}: {tool['description']} (params: {params})")

        # ---- Prompt to run external_action ----
        exec_choice = input("\nRun external_action with this request? (y/N): ").strip().lower()
        if exec_choice == "y":
            act_res = await gateway.external_action(user_input)
            print("\n--- external_action result ---")
            print(act_res)
        else:
            print("Skipped execution.")



if __name__ == "__main__":
    asyncio.run(interactive_demo())
