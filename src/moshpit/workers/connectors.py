"""claude.ai connectors (Discord, EstiMate, Drive, Gmail) for the source fetcher: read tools only.

Connector tools are named mcp__claude_ai_<Server_Name>__<tool>. The server name is the user's own
(for example "Team Discord"), so a tool is matched by a keyword in the server name plus the tool name.
The list is deny by default: read-only annotations are missing on some connectors, so they are not used.
"""

PREFIX = "mcp__claude_ai_"

# kind: (keyword in the server name, read tools)
READ_TOOLS: dict[str, tuple[str, frozenset[str]]] = {
    "discord": ("discord", frozenset({
        "list_guilds", "get_guild_info", "list_channels", "get_channel_info", "list_threads", "read_messages",
        "search_messages"})),
    "estimate": ("estimate", frozenset({
        "get_project", "list_projects", "get_estimation", "list_estimations", "get_template", "list_templates",
        "list_role_templates", "list_currencies", "search"})),
    "drive": ("drive", frozenset({
        "read_file_content", "download_file_content", "get_file_metadata", "list_recent_files", "search_files",
        "list_shared_drives", "get_shared_drive_metadata", "list_file_revisions"})),
    "gmail": ("gmail", frozenset({
        "get_thread", "get_message", "search_threads", "list_labels", "download_gmail_attachment"})),
}


def split(tool: str) -> tuple[str, str] | None:
    """(server part, tool name) of a connector tool, or None for any other tool."""
    if not tool.startswith(PREFIX):
        return None
    server, sep, name = tool[len(PREFIX):].rpartition("__")
    return (server, name) if sep and server and name else None


def kind_of(tool: str) -> str | None:
    """The source kind a connector tool belongs to, if it is on the read list."""
    parts = split(tool)
    if not parts:
        return None
    server, name = parts
    for kind, (keyword, names) in READ_TOOLS.items():
        if keyword in server.lower() and name in names:
            return kind
    return None


def is_connector(tool: str) -> bool:
    return split(tool) is not None


def allowed(tool: str) -> bool:
    """True only for a read tool on a known connector. Send, post, write, delete and unknown tools are False."""
    return kind_of(tool) is not None


def describe() -> str:
    """The read tools per source kind, for the fetcher prompt."""
    return "\n".join(f"- {kind}: {', '.join(sorted(names))}" for kind, (_, names) in READ_TOOLS.items())
