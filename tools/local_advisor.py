"""Optional local GGUF advisor. No model downloads or hosted provider calls."""

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys


def response_schema(families):
    # Constrain decoding as well as validating the actual reply in the caller.
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["hypothesis", "verify"],
        "properties": {
            "hypothesis": {"type": "string", "minLength": 1},
            "verify": {"type": "string", "minLength": 1},
            "proposal": {
                "type": "object",
                "additionalProperties": False,
                "required": ["family", "scale"],
                "properties": {
                    "family": {"enum": list(families)},
                    "scale": {"enum": [0.1, 0.5, 1, 2, 10]},
                },
            },
        },
    }


def advise(model, prompt):
    from llama_cpp import Llama

    with model.open("rb") as weights:
        digest = hashlib.file_digest(weights, "sha256").hexdigest()
    engine = Llama(
        model_path=str(model),
        seed=1,
        n_ctx=4096,
        n_threads=4,
        n_threads_batch=4,
        verbose=False,
    )
    reply = engine.create_chat_completion(
        messages=[
            {
                "role": "system",
                "content": "Keep each field to one short sentence. Only evidence contains observations. Allowed families are for optional proposals only.",
            },
            {"role": "user", "content": json.dumps(prompt)},
        ],
        temperature=0,
        max_tokens=384,
        response_format={
            "type": "json_object",
            "schema": response_schema(prompt["allowed_families"]),
        },
    )
    body = json.loads(reply["choices"][0]["message"]["content"])
    if not isinstance(body, dict):
        raise ValueError("expected a JSON object")
    body["model"] = "local GGUF sha256:" + digest
    body["version"] = "llama-cpp-python " + version("llama-cpp-python")
    return body


if __name__ == "__main__":
    print(json.dumps(advise(Path(sys.argv[1]), json.load(sys.stdin))))
