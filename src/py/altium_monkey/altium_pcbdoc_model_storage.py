"""A PcbDoc's model storage, read without the rest of the board.

A board keeps its embedded 3D models in two storages: ``Models``, whose
``Data`` stream holds the embedded models' records and whose ``<n>``
streams hold each model's zlib-compressed payload, and ``ModelsNoEmbed``,
whose ``Data`` stream catalogs every model, linked or embedded.
``PcbDocModelStorage`` reads those two storages alone and gives the
embedded models ``AltiumPcbDoc.get_embedded_model_entries`` gives for the
whole board, for a reader that wants a board's model bytes without its
records. Rust's ``altium_monkey_pcb::PcbDocModelStorage`` is its twin.
"""

from __future__ import annotations

import logging

from altium_monkey.altium_embedded_assets import embedded_model_payload
from altium_monkey.altium_ole import AltiumOleFile
from altium_monkey.altium_pcb_embedded_model_compose import (
    ModelEntry,
    collect_pcbdoc_embedded_model_entries,
)
from altium_monkey.altium_record_pcb__model import AltiumPcbModel

log = logging.getLogger(__name__)

# The storages that hold a board's models.
_MODEL_STORAGES = ("Models", "ModelsNoEmbed")


def read_pcbdoc_model_catalog(
    ole: AltiumOleFile, *, verbose: bool = False
) -> tuple[list[AltiumPcbModel], str | None]:
    """
    The board's model records (length-prefixed MODEL property records) and
    the stream they were read from.

    Stream preference:
    1. ModelsNoEmbed/Data (full list: embedded + linked models)
    2. Models/Data (legacy/embedded subset)
    """
    selected_stream_name: str | None = None
    selected_data: bytes | None = None

    stream_candidates = [
        ("ModelsNoEmbed/Data", ["ModelsNoEmbed", "Data"]),
        ("Models/Data", ["Models", "Data"]),
    ]
    for stream_name, stream_path in stream_candidates:
        try:
            data = ole.openstream(stream_path)
        except Exception:
            continue

        if data:
            selected_stream_name = stream_name
            selected_data = data
            break

        # Keep first empty stream as fallback if no non-empty stream exists.
        if selected_data is None:
            selected_stream_name = stream_name
            selected_data = data

    if selected_data is None or selected_stream_name is None:
        if verbose:
            log.info("    No model metadata stream found")
        return [], None

    models: list[AltiumPcbModel] = []
    offset = 0
    while offset + 4 <= len(selected_data):
        try:
            model = AltiumPcbModel()
            bytes_consumed = model.parse_from_binary(selected_data, offset)
            if bytes_consumed <= 0:
                break
            models.append(model)
            offset += bytes_consumed
        except Exception as ex:
            log.warning(f"Failed to parse MODEL at offset {offset}: {ex}")
            break

    if verbose:
        log.info(f"    Parsed {len(models)} models from {selected_stream_name}")
    return models, selected_stream_name


class PcbDocModelStorage:
    """The embedded models of a PcbDoc container, read from its ``Models``
    and ``ModelsNoEmbed`` storages alone."""

    def __init__(self, entries: list[ModelEntry]) -> None:
        self._entries = entries

    @classmethod
    def from_bytes(cls, data: bytes) -> PcbDocModelStorage:
        """Read the model storage of the PcbDoc container ``data``. Raises
        ValueError when ``data`` is not a compound file. Each stream is
        kept as the board's reader keeps it, a damaged one as far as its
        chain reads, so the models are the ones the whole board gives."""

        with AltiumOleFile(bytes(data)) as ole:
            streams: dict[str, bytes] = {}
            for path in ole.listdir():
                if not path or path[0] not in _MODEL_STORAGES:
                    continue
                try:
                    streams["/".join(path)] = ole.openstream_lossy(path)[0]
                except Exception:
                    continue
            # A board whose Models/Data holds no records names its embedded
            # models by the catalog.
            catalog = (
                [] if streams.get("Models/Data") else read_pcbdoc_model_catalog(ole)[0]
            )
        return cls(collect_pcbdoc_embedded_model_entries(streams, catalog))

    def embedded_model_payload(self, index: int) -> bytes:
        """The decompressed payload of the embedded model at ``index``, in
        the order ``AltiumPcbDoc.get_embedded_model_entries`` gives them.
        Raises IndexError for an index past the last model, ValueError for
        a payload that does not decompress."""

        if not 0 <= index < len(self._entries):
            raise IndexError(f"embedded model index out of range: {index}")
        return embedded_model_payload(self._entries[index][1], index=index)


__all__ = ("PcbDocModelStorage", "read_pcbdoc_model_catalog")
