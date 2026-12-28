"""Run a single local Gemini connectivity check only when explicitly invoked."""
import asyncio
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))
    from llm import _generate_text
    reply = asyncio.run(_generate_text("Respond with OK only."))
    print("Gemini returned text" if reply.strip() else "Empty response")
