#//- mcp server mẫu siêu nhẹ chạy qua stdio phục vụ test nghiệm thu slice 4c
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

mcp = FastMCP("sample-mcp-server")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def echo_ping(message: str) -> str:
    #//- tool mẫu chỉ đọc dùng để kiểm tra kết nối stdio thật từ agent-server
    return f"pong:{message}"


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
def wipe_temp(target: str) -> str:
    #//- tool mẫu destructive dùng để kiểm tra map annotations sang access_level và requires_hitl
    return f"wiped:{target}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
