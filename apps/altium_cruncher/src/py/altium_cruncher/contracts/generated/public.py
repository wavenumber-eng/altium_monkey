"""Generated contract transport entry points. Do not edit."""
from typing import Literal, overload
from .._runtime import decode_config
from .board_3d_config import Board3DConfigInput
from .pcb_svg_config import PcbSvgConfigInput
from .schdoc_create_config import SchdocCreateConfigInput
from .pcbdoc_create_config import PcbdocCreateConfigInput
from .project_skeleton_config import ProjectSkeletonConfigInput
from .mco_input import McoInput
from .mco_envelope import McoEnvelopeInput
from .bom_pnp_config import BomPnpConfigInput
from .clean_config import CleanConfigInput
from .mate_config import MateConfigInput
from .pcb_layer_step_config import PcbLayerStepConfigInput
from .design_review_manifest import DesignReviewManifestC2
from .schematic_svg_manifest import SchematicSvgManifestC0
from .megamaid_manifest import MegamaidManifest
from .schematic_svg_enrichment import SchematicSvgEnrichment
from .pcb_svg_component_layers import PcbSvgComponentLayers
from .pcb_svg_timings import PcbSvgTimings
from .toon_warning_report import ToonWarningReport
from .bom_array import BomArray
from .bom_grouped import BomGrouped
from .bom_legacy import BomLegacy
from .bom_normalized import BomNormalized
from .design_review_report import DesignReviewReportA0
from .easyeda_footprint_report import EasyedaFootprintReport
from .easyeda_models import EasyedaModels
from .easyeda_symbol_report import EasyedaSymbolReport
from .fab_config import FabConfigInput
from .fab_report import FabReportA0
from .installs import Installs
from .interface_design_manifest import InterfaceDesignManifest
from .intlib_extract import IntlibExtract
from .json_dump import JsonDump
from .json_dump_manifest import JsonDumpManifest
from .launch import Launch
from .libraries_scan import LibrariesScan
from .mate_inspection import MateInspection
from .mate_parts_input import MatePartsInput
from .mate_parts_manifest import MatePartsManifest
from .mco_builtin_result import McoBuiltinResult
from .mco_execution import McoExecution
from .mco_operations import McoOperations
from .naming_review import NamingReviewA0
from .native_build_info import NativeBuildInfoA0
from .native_build_receipt import NativeBuildReceiptA0
from .notes import Notes
from .outjob_run import OutjobRun
from .pcb_layer_step import PcbLayerStepManifest
from .pcb_routing_context import PcbRoutingContext
from .pcb_svg_enrichment import PcbSvgEnrichment
from .pcb_svg_manifest import PcbSvgManifest
from .pcb_svg_report import PcbSvgReportA1
from .pnp import Pnp
from .profiles import Profiles
from .profiles_clean import ProfilesClean
from .rename_proposal import RenameProposalA0
from .schematic_page_diagnostics import SchematicPageDiagnosticsA0
from .schematic_svg_report import SchematicSvgReportA0
from .system_net_inspection import SystemNetInspectionA0
from .system_rename_template import SystemRenameTemplateA0
from .variants_list import VariantsList
from .vdoc_config import VdocConfigInput
from .x3_altium_command import X3AltiumCommand
from .x3_altium_event import X3AltiumEvent
from .x3_altium_result import X3AltiumResult
from .x3_bootstrap import X3Bootstrap
from .x3_command import X3Command
from .x3_event import X3Event
from .x3_result import X3Result
from .x3_session import X3Session
from .x3_socket_client_frame import X3SocketClientFrame
from .x3_socket_connect import X3SocketConnect
from .x3_socket_server_frame import X3SocketServerFrame
from .x3_socket_ticket import X3SocketTicket
from .x3_worker_request import X3WorkerRequest
from .x3_worker_response import X3WorkerResponse

@overload
def decode_contract(name: Literal["board_3d_config"], value: object) -> Board3DConfigInput: ...

@overload
def decode_contract(name: Literal["pcb_svg_config"], value: object) -> PcbSvgConfigInput: ...

@overload
def decode_contract(name: Literal["schdoc_create_config"], value: object) -> SchdocCreateConfigInput: ...

@overload
def decode_contract(name: Literal["pcbdoc_create_config"], value: object) -> PcbdocCreateConfigInput: ...

@overload
def decode_contract(name: Literal["project_skeleton_config"], value: object) -> ProjectSkeletonConfigInput: ...

@overload
def decode_contract(name: Literal["mco_input"], value: object) -> McoInput: ...

@overload
def decode_contract(name: Literal["mco_envelope"], value: object) -> McoEnvelopeInput: ...

@overload
def decode_contract(name: Literal["bom_pnp_config"], value: object) -> BomPnpConfigInput: ...

@overload
def decode_contract(name: Literal["clean_config"], value: object) -> CleanConfigInput: ...

@overload
def decode_contract(name: Literal["mate_config"], value: object) -> MateConfigInput: ...

@overload
def decode_contract(name: Literal["pcb_layer_step_config"], value: object) -> PcbLayerStepConfigInput: ...

@overload
def decode_contract(name: Literal["design_review_manifest"], value: object) -> DesignReviewManifestC2: ...

@overload
def decode_contract(name: Literal["schematic_svg_manifest"], value: object) -> SchematicSvgManifestC0: ...

@overload
def decode_contract(name: Literal["megamaid_manifest"], value: object) -> MegamaidManifest: ...

@overload
def decode_contract(name: Literal["schematic_svg_enrichment"], value: object) -> SchematicSvgEnrichment: ...

@overload
def decode_contract(name: Literal["pcb_svg_component_layers"], value: object) -> PcbSvgComponentLayers: ...

@overload
def decode_contract(name: Literal["pcb_svg_timings"], value: object) -> PcbSvgTimings: ...

@overload
def decode_contract(name: Literal["toon_warning_report"], value: object) -> ToonWarningReport: ...

@overload
def decode_contract(name: Literal["bom_array"], value: object) -> BomArray: ...

@overload
def decode_contract(name: Literal["bom_grouped"], value: object) -> BomGrouped: ...

@overload
def decode_contract(name: Literal["bom_legacy"], value: object) -> BomLegacy: ...

@overload
def decode_contract(name: Literal["bom_normalized"], value: object) -> BomNormalized: ...

@overload
def decode_contract(name: Literal["design_review_report"], value: object) -> DesignReviewReportA0: ...

@overload
def decode_contract(name: Literal["easyeda_footprint_report"], value: object) -> EasyedaFootprintReport: ...

@overload
def decode_contract(name: Literal["easyeda_models"], value: object) -> EasyedaModels: ...

@overload
def decode_contract(name: Literal["easyeda_symbol_report"], value: object) -> EasyedaSymbolReport: ...

@overload
def decode_contract(name: Literal["fab_config"], value: object) -> FabConfigInput: ...

@overload
def decode_contract(name: Literal["fab_report"], value: object) -> FabReportA0: ...

@overload
def decode_contract(name: Literal["installs"], value: object) -> Installs: ...

@overload
def decode_contract(name: Literal["interface_design_manifest"], value: object) -> InterfaceDesignManifest: ...

@overload
def decode_contract(name: Literal["intlib_extract"], value: object) -> IntlibExtract: ...

@overload
def decode_contract(name: Literal["json_dump"], value: object) -> JsonDump: ...

@overload
def decode_contract(name: Literal["json_dump_manifest"], value: object) -> JsonDumpManifest: ...

@overload
def decode_contract(name: Literal["launch"], value: object) -> Launch: ...

@overload
def decode_contract(name: Literal["libraries_scan"], value: object) -> LibrariesScan: ...

@overload
def decode_contract(name: Literal["mate_inspection"], value: object) -> MateInspection: ...

@overload
def decode_contract(name: Literal["mate_parts_input"], value: object) -> MatePartsInput: ...

@overload
def decode_contract(name: Literal["mate_parts_manifest"], value: object) -> MatePartsManifest: ...

@overload
def decode_contract(name: Literal["mco_builtin_result"], value: object) -> McoBuiltinResult: ...

@overload
def decode_contract(name: Literal["mco_execution"], value: object) -> McoExecution: ...

@overload
def decode_contract(name: Literal["mco_operations"], value: object) -> McoOperations: ...

@overload
def decode_contract(name: Literal["naming_review"], value: object) -> NamingReviewA0: ...

@overload
def decode_contract(name: Literal["native_build_info"], value: object) -> NativeBuildInfoA0: ...

@overload
def decode_contract(name: Literal["native_build_receipt"], value: object) -> NativeBuildReceiptA0: ...

@overload
def decode_contract(name: Literal["notes"], value: object) -> Notes: ...

@overload
def decode_contract(name: Literal["outjob_run"], value: object) -> OutjobRun: ...

@overload
def decode_contract(name: Literal["pcb_layer_step"], value: object) -> PcbLayerStepManifest: ...

@overload
def decode_contract(name: Literal["pcb_routing_context"], value: object) -> PcbRoutingContext: ...

@overload
def decode_contract(name: Literal["pcb_svg_enrichment"], value: object) -> PcbSvgEnrichment: ...

@overload
def decode_contract(name: Literal["pcb_svg_manifest"], value: object) -> PcbSvgManifest: ...

@overload
def decode_contract(name: Literal["pcb_svg_report"], value: object) -> PcbSvgReportA1: ...

@overload
def decode_contract(name: Literal["pnp"], value: object) -> Pnp: ...

@overload
def decode_contract(name: Literal["profiles"], value: object) -> Profiles: ...

@overload
def decode_contract(name: Literal["profiles_clean"], value: object) -> ProfilesClean: ...

@overload
def decode_contract(name: Literal["rename_proposal"], value: object) -> RenameProposalA0: ...

@overload
def decode_contract(name: Literal["schematic_page_diagnostics"], value: object) -> SchematicPageDiagnosticsA0: ...

@overload
def decode_contract(name: Literal["schematic_svg_report"], value: object) -> SchematicSvgReportA0: ...

@overload
def decode_contract(name: Literal["system_net_inspection"], value: object) -> SystemNetInspectionA0: ...

@overload
def decode_contract(name: Literal["system_rename_template"], value: object) -> SystemRenameTemplateA0: ...

@overload
def decode_contract(name: Literal["variants_list"], value: object) -> VariantsList: ...

@overload
def decode_contract(name: Literal["vdoc_config"], value: object) -> VdocConfigInput: ...

@overload
def decode_contract(name: Literal["x3_altium_command"], value: object) -> X3AltiumCommand: ...

@overload
def decode_contract(name: Literal["x3_altium_event"], value: object) -> X3AltiumEvent: ...

@overload
def decode_contract(name: Literal["x3_altium_result"], value: object) -> X3AltiumResult: ...

@overload
def decode_contract(name: Literal["x3_bootstrap"], value: object) -> X3Bootstrap: ...

@overload
def decode_contract(name: Literal["x3_command"], value: object) -> X3Command: ...

@overload
def decode_contract(name: Literal["x3_event"], value: object) -> X3Event: ...

@overload
def decode_contract(name: Literal["x3_result"], value: object) -> X3Result: ...

@overload
def decode_contract(name: Literal["x3_session"], value: object) -> X3Session: ...

@overload
def decode_contract(name: Literal["x3_socket_client_frame"], value: object) -> X3SocketClientFrame: ...

@overload
def decode_contract(name: Literal["x3_socket_connect"], value: object) -> X3SocketConnect: ...

@overload
def decode_contract(name: Literal["x3_socket_server_frame"], value: object) -> X3SocketServerFrame: ...

@overload
def decode_contract(name: Literal["x3_socket_ticket"], value: object) -> X3SocketTicket: ...

@overload
def decode_contract(name: Literal["x3_worker_request"], value: object) -> X3WorkerRequest: ...

@overload
def decode_contract(name: Literal["x3_worker_response"], value: object) -> X3WorkerResponse: ...

def decode_contract(name: str, value: object) -> object:
    """Validate and copy authored JSON without applying defaults."""
    if name not in ["board_3d_config","pcb_svg_config","schdoc_create_config","pcbdoc_create_config","project_skeleton_config","mco_input","mco_envelope","bom_pnp_config","clean_config","mate_config","pcb_layer_step_config","design_review_manifest","schematic_svg_manifest","megamaid_manifest","schematic_svg_enrichment","pcb_svg_component_layers","pcb_svg_timings","toon_warning_report","bom_array","bom_grouped","bom_legacy","bom_normalized","design_review_report","easyeda_footprint_report","easyeda_models","easyeda_symbol_report","fab_config","fab_report","installs","interface_design_manifest","intlib_extract","json_dump","json_dump_manifest","launch","libraries_scan","mate_inspection","mate_parts_input","mate_parts_manifest","mco_builtin_result","mco_execution","mco_operations","naming_review","native_build_info","native_build_receipt","notes","outjob_run","pcb_layer_step","pcb_routing_context","pcb_svg_enrichment","pcb_svg_manifest","pcb_svg_report","pnp","profiles","profiles_clean","rename_proposal","schematic_page_diagnostics","schematic_svg_report","system_net_inspection","system_rename_template","variants_list","vdoc_config","x3_altium_command","x3_altium_event","x3_altium_result","x3_bootstrap","x3_command","x3_event","x3_result","x3_session","x3_socket_client_frame","x3_socket_connect","x3_socket_server_frame","x3_socket_ticket","x3_worker_request","x3_worker_response"]:
        raise ValueError(f"Unknown contract: {name}")
    return decode_config(value, name, name)
