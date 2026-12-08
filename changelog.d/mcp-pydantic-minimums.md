Fixed
Installing Tares next to an older mcp or pydantic could leave it unable to start its MCP endpoint: Tares said it ran on mcp 1.2 and pydantic 2.0, but it needs mcp 1.23 and pydantic 2.12. The minimums now say so.
