"""Retrieval benchmark. Run with cwd = a clean checkout. Prints a summary, writes JSON.

usage, from the project root:
    python benchmarks/retrieval/bench.py LABEL OUT.json [--llm] [--scoped] [--no-embed] [--dev-fails]
Needs a local Ollama with nomic-embed-text. --llm also uses the configured selector model,
which can be set with JARVIS_SELECTOR_PROVIDER and JARVIS_SELECTOR_MODEL.
Each case lists required groups: every group needs at least one of its tools.
"holdout" cases are not looked at while fixing, to detect overfitting.
"""
import json, logging, os, sys, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
logging.disable(logging.CRITICAL)
from app.tools import ToolMetadata, ToolRegistry, DiscoveryRequest
from app.tools import selector as llm_selector
from jarvismcp.retrieval.selector import DeterministicToolSelector

label, out = sys.argv[1], sys.argv[2]
USE_LLM, SCOPED, NO_EMBED = "--llm" in sys.argv, "--scoped" in sys.argv, "--no-embed" in sys.argv
HERE = Path(__file__).parent
CAT = json.loads((HERE / "catalog.json").read_text())

def T(name, cap, desc, *params, required=()):
    s, t = name.split("__", 1)
    return dict(name=name, server=s, tool_name=t, capability=cap, description=desc,
                input_schema={"type": "object", "required": list(required),
                              "properties": {p: {"type": "string", "description": p.replace("_", " ")} for p in params}})

CAT += [
    T("playwright__browser_click", "browser", "Perform click on a web page element.", "element", "ref"),
    T("playwright__browser_snapshot", "browser", "Capture accessibility snapshot of the current page, better than screenshot."),
    T("playwright__browser_take_screenshot", "browser", "Take a screenshot of the current page.", "filename"),
    T("playwright__browser_type", "browser", "Type text into an editable element.", "element", "text"),
    T("terminal__sendKey", "terminal", "Send a key press to the terminal session.", "sessionId", "key"),
    T("terminal__getContent", "terminal", "Read the current visible output of a terminal session.", "sessionId"),
    T("memory__create_entities", "memory", "Create multiple new entities in the knowledge graph.", "entities"),
    T("memory__add_observations", "memory", "Add new observations to existing entities in the knowledge graph.", "observations"),
    T("firecrawl__firecrawl_search", "web_research", "Search the web and optionally scrape result pages.", "query"),
    T("tavily__tavily_extract", "web_research", "Extract raw content from one or more URLs.", "urls"),
    T("calendar__create_event", "general", "Create a calendar entry with a title and start time.", "title", "start"),
    T("calendar__list_events", "general", "List calendar entries between two dates.", "from_date", "to_date"),
    T("billing__refund_invoice", "general", "Issue a credit against a paid invoice.", "invoice_id", "amount"),
    T("github__create_issue", "general", "Create a new issue in a GitHub repository.", "repo", "title", "body"),
    T("github__list_pull_requests", "general", "List open pull requests for a repository.", "repo"),
    T("media__get_audio_transcript", "general", "Convert an audio file into written text.", "path"),
    T("weather__get_forecast", "general", "Get the weather forecast for a city.", "city"),
]
WEB = ["exa__web_search_exa", "tavily__tavily_search", "firecrawl__firecrawl_search"]
PROD = ["exa__product_search_exa", "exa__web_search_exa"]
EXTRACT = ["firecrawl__firecrawl_scrape", "tavily__tavily_extract"]
SEND = ["whatsapp__send_message"]
CONTACT = ["whatsapp__search_contacts", "whatsapp__list_chats"]
CHATS = ["whatsapp__list_chats"]
MSGS = ["whatsapp__list_messages"]
NAV = ["playwright__browser_navigate"]
TERM = ["terminal__type"]
MEM = ["memory__search_nodes", "memory__read_graph"]
C = [  # (split, query, groups)
 ("dev", "open youtube", [NAV]),
 ("dev", "open the website example.com", [NAV]),
 ("holdout", "go to example.com and take a look", [NAV]),
 ("dev", "take a screenshot of the current page", [["playwright__browser_take_screenshot"]]),
 ("holdout", "click the login button on the page", [["playwright__browser_click"]]),
 ("dev", "run the tests", [TERM]),
 ("holdout", "run pytest in the terminal", [TERM]),
 ("dev", "execute git status", [TERM]),
 ("holdout", "start the dev server", [TERM]),
 ("dev", "scrape example.com", [EXTRACT]),
 ("dev", "summarize this blog post https://example.com/post", [EXTRACT]),
 ("holdout", "read the article at https://example.com/a and tell me the main idea", [EXTRACT]),
 ("dev", "what did alex say yesterday", [MSGS]),
 ("holdout", "show my latest whatsapp messages", [MSGS]),
 ("dev", "find priya's phone number", [["whatsapp__search_contacts"]]),
 ("holdout", "send hello to mom on whatsapp", [SEND, CONTACT]),
 ("dev", "text sam that I'm running late", [SEND, CONTACT]),
 ("holdout", "drop a quick update in the family group saying dinner is at 8", [SEND, CHATS]),
 ("dev", "let the team know the release is delayed", [SEND, CHATS]),
 ("dev", "send the photo holiday.jpg to dad on whatsapp", [["whatsapp__send_file"], CONTACT]),
 ("holdout", "react with a thumbs up to that message", [["whatsapp__send_reaction"]]),
 ("dev", "list files in the current directory", [["filesystem__list_directory"]]),
 ("holdout", "read notes.txt", [["filesystem__read_file"]]),
 ("dev", "save these notes to report.md", [["filesystem__write_file"]]),
 ("holdout", "what's inside the projects folder", [["filesystem__list_directory"]]),
 ("dev", "what do you remember about my coffee preferences", [MEM]),
 ("holdout", "what did i tell you about my favourite coffee", [MEM]),
 ("dev", "remember that my birthday is in june", [["memory__create_entities", "memory__add_observations"]]),
 ("holdout", "forget everything you stored about bob", [["memory__delete_entities"]]),
 ("dev", "what are the latest developments in solid state batteries", [WEB]),
 ("holdout", "any news on the rust 2024 edition", [WEB]),
 ("dev", "compare sony wh-1000xm5 and bose qc ultra headphones", [PROD]),
 ("holdout", "which robot vacuum is the best value right now", [PROD]),
 ("dev", "research ev charging trends and send a summary to alex on whatsapp", [WEB, SEND, CONTACT]),
 ("holdout", "compare the top 3 laptops and post the result in the squad whatsapp group", [PROD, SEND, CHATS]),
 ("dev", "summarize https://example.com/a and send it to priya on whatsapp", [EXTRACT, SEND, CONTACT]),
 ("holdout", "recall what you know about priya and message her a birthday note", [MEM, SEND, CONTACT]),
 ("dev", "research quantum computing and save it to quantum.md", [WEB, ["filesystem__write_file"]]),
 # Semantic: little or no shared vocabulary with the tool.
 ("dev", "pencil in lunch with sam next tuesday", [["calendar__create_event"]]),
 ("holdout", "put a dentist appointment on my schedule for friday", [["calendar__create_event"]]),
 ("dev", "give this customer their money back for invoice 1182", [["billing__refund_invoice"]]),
 ("holdout", "turn this voice recording into text", [["media__get_audio_transcript"]]),
 ("dev", "will i need an umbrella in chennai tomorrow", [["weather__get_forecast"]]),
 ("holdout", "file a bug about the login crash in the jarvis repo", [["github__create_issue"]]),
 ("dev", "what code reviews are waiting on the jarvis repo", [["github__list_pull_requests"]]),
 # No tools.
 ("dev", "hello there", []),
 ("holdout", "thanks, that was helpful", []),
 ("dev", "what is 2 plus 2", []),
 ("holdout", "tell me a joke", []),
 ("dev", "explain what recursion means", []),
]

reg = ToolRegistry()
reg.register_tools([ToolMetadata(**t) for t in CAT])
hybrid = hasattr(reg, "semantic_index")
if hybrid:
    idx = len(reg.semantic_index.indexed_tool_names)
    print(f"{label}: indexed {idx}/{len(CAT)} tools with {reg.semantic_index.embedder.model_name}")
    assert NO_EMBED or idx == len(CAT), "real embeddings were expected"

route = None
if SCOPED:
    from app.agents.multi_agent import _CAPABILITY_INTENT_PATTERNS, CAPABILITY_REGISTRY
    def route(q):
        s = set()
        for cap, pat in _CAPABILITY_INTENT_PATTERNS.items():
            if pat.search(q) and cap in CAPABILITY_REGISTRY:
                s.update(CAPABILITY_REGISTRY[cap]["mcps"])
        return s

det = DeterministicToolSelector()
def groups_ok(names, groups):
    return all(set(g) & set(names) for g in groups)

rows = []
for split, q, groups in C:
    t = time.time()
    kw = dict(query=q, enabled_only=True, available_only=True)
    if SCOPED:
        srv = route(q)
        cands = reg.discover(DiscoveryRequest(servers=tuple(sorted(srv)), **kw)).candidates if srv else []
    else:
        cands = reg.discover(DiscoveryRequest(**kw)).candidates
    dt = time.time() - t
    names = [m.name for m in cands]
    d = det.select(q, cands) if cands else []
    row = dict(split=split, q=q, want=groups, cands=names, det=d, ms=int(dt * 1000),
               found=groups_ok(names, groups), det_ok=groups_ok(d, groups))
    fb = llm_selector._fallback_select(q, cands, None, None) if (cands and hasattr(llm_selector, "_fallback_select")) else d
    row.update(fb=fb, fb_ok=groups_ok(fb, groups))
    if USE_LLM:
        t = time.time()
        l = llm_selector.select(q, cands) if cands else []
        row.update(llm=l, llm_ok=groups_ok(l, groups), llm_s=round(time.time() - t, 1))
    rows.append(row)
json.dump(rows, open(out, "w"), indent=1)

def summarize(rs, name):
    tool = [r for r in rs if r["want"]]
    none = [r for r in rs if not r["want"]]
    line = (f"{name:8} n={len(rs):2} found={sum(r['found'] for r in tool):2}/{len(tool)} det_kept={sum(r['det_ok'] for r in tool):2}/{len(tool)} llm_down_kept={sum(r['fb_ok'] for r in tool):2}/{len(tool)}")
    if USE_LLM:
        line += f" llm_kept={sum(r['llm_ok'] for r in tool):2}/{len(tool)} llm_sel={sum(len(r['llm']) for r in tool)/max(1,len(tool)):.1f}"
        line += f" notool_clean_llm={sum(not r['llm'] for r in none)}/{len(none)}"
    line += (f" avg_cands={sum(len(r['cands']) for r in tool)/max(1,len(tool)):.1f} avg_det_sel={sum(len(r['det']) for r in tool)/max(1,len(tool)):.1f}"
             f" notool_cands={sum(len(r['cands']) for r in none)/max(1,len(none)):.1f} notool_clean_det={sum(not r['det'] for r in none)}/{len(none)}")
    print(line)

print(f"--- {label}" + (" [scoped]" if SCOPED else ""))
summarize(rows, "all")
if "--dev-fails" in sys.argv:
    summarize([r for r in rows if r["split"] == "dev"], "dev")
    print("dev misses in discovery:")
    for r in rows:
        if r["split"] == "dev" and r["want"] and not r["found"]:
            print("  ", r["q"], "->", r["cands"][:6])
    print("dev misses in det selection:")
    for r in rows:
        if r["split"] == "dev" and r["want"] and r["found"] and not r["det_ok"]:
            print("  ", r["q"], "->", r["det"][:6])
print(f"latency p50 discovery {sorted(r['ms'] for r in rows)[len(rows)//2]}ms")
