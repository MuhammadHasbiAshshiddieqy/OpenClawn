from tools.base import Tool
from tools.sandbox import DockerSandbox, SandboxUnavailable


class CodeRunTool(Tool):
    name = "code_run"
    requires_approval = True  # selalu butuh approval — eksekusi kode

    def __init__(self):
        self.sandbox = DockerSandbox()

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        code = input_data.get("code", "")
        if not code:
            return {"error": "Tidak ada kode untuk dijalankan"}
        try:
            return await self.sandbox.run_python(code)
        except SandboxUnavailable as e:
            return {"error": f"{e}. code_run butuh Docker dan tidak akan jalan di host."}

    def schema(self) -> dict:
        return {
            "name": "code_run",
            "description": "Jalankan kode Python dalam sandbox terisolasi (no network)",
            "input_schema": {
                "type": "object",
                "properties": {"code": {"type": "string"}},
                "required": ["code"],
            },
        }
