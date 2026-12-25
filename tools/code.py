from tools.base import Tool
import tools.sandbox as _sandbox_mod
from tools.sandbox import DockerSandbox, SandboxUnavailable, create_sandbox


class CodeRunTool(Tool):
    name = "code_run"
    requires_approval = True  # selalu butuh approval — eksekusi kode

    def __init__(self, config=None):
        self._config = config
        self._default_sandbox = create_sandbox(config)
        self.sandbox = self._default_sandbox

    def _active_sandbox(self):
        if self.sandbox is not self._default_sandbox:
            return self.sandbox
        cfg = self._config if self._config is not None else _sandbox_mod.CONFIG
        if getattr(cfg, "sandbox_profile", "docker") == "wasm" and isinstance(
            self.sandbox, DockerSandbox
        ):
            return create_sandbox(cfg)
        return self.sandbox

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        code = input_data.get("code", "")
        if not code:
            return {"error": "Tidak ada kode untuk dijalankan"}
        try:
            return await self._active_sandbox().run_python(code)
        except SandboxUnavailable as e:
            return {
                "error": (
                    f"{e}. code_run butuh sandbox terisolasi (Docker/Wasm) "
                    "dan tidak akan jalan di host."
                )
            }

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
