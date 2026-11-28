"""Read project metadata through Monkey without opening referenced files."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import cast

from altium_cruncher.contracts.generated.public import decode_contract
from altium_cruncher.contracts.generated.x3_worker_request import ProjectRequest
from altium_cruncher.contracts.generated.x3_worker_response import ProjectResponse


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("Unexpected Monkey project metadata")
    return cast(Mapping[str, object], value)


def _variant(name: str, value: object) -> dict[str, object]:
    data = _mapping(value)
    return {
        "name": name,
        "unique_id": data["unique_id"],
        "allow_fabrication": data["allow_fabrication"],
        "dnp": data["DNP"],
        "variations": data["variations"],
        "parameters": data["parameters"],
        "param_variations": data["param_variations"],
        "parameter_overrides": data["parameter_overrides"],
    }


def inspect_project(request: ProjectRequest) -> ProjectResponse:
    """Preserve the public project-tree inventory and authored variant metadata."""
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    path = Path(request["path"])
    project = AltiumPrjPcb(path)
    response = decode_contract(
        "x3_worker_response",
        {
            "protocol": request["protocol"],
            "request_id": request["request_id"],
            "kind": "project",
            "name": path.stem,
            "documents": [
                {"path": document["path"], "unique_id": document["unique_id"]}
                for document in project.documents
            ],
            "parameters": project.parameters,
            "current_variant": project.get_current_variant(),
            "variants": [
                _variant(name, data) for name, data in project.variants.items()
            ],
        },
    )
    assert response["kind"] == "project"
    return response
