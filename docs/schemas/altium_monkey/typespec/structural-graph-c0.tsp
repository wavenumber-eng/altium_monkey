import "@typespec/json-schema";

using TypeSpec.JsonSchema;
namespace Wavenumber.AltiumMonkey.Structural;

/** Definition-local opaque nonempty identity. Names and source paths are not refs. */
@minLength(1)
scalar StructuralIdentity extends string;

/** A physical component (no definition_ref), or one composed child occurrence. */
model StructuralInstance {
  id: StructuralIdentity;
  definition_ref?: StructuralIdentity;
}

/** Physical pin identity; instance_ref identifies its physical component. */
model StructuralTerminal {
  id: StructuralIdentity;
  instance_ref?: StructuralIdentity;
}

/** Membership is stored once, at its owning definition. */
model StructuralTerminalMember {
  type: "terminal";
  terminal_ref: StructuralIdentity;
}

/** Immediate child binding. Deep instance paths are derived by traversal. */
model StructuralChildNetMember {
  type: "child_net";
  instance_ref: StructuralIdentity;
  net_ref: StructuralIdentity;
}

union StructuralMember {
  terminal: StructuralTerminalMember,
  childNet: StructuralChildNetMember,
}

model StructuralNet {
  id: StructuralIdentity;
  /** Compiled primary name when one exists. System closure has no primary. */
  name?: string;
  members: StructuralMember[];
}

/** Component kinds that bridge nets: Altium Net Tie, In BOM (kind 3) or No BOM (kind 4). */
union NetBridgeKind {
  netTieBom: "net_tie_bom",
  netTieNoBom: "net_tie_no_bom",
}

/** One pin of a bridge component; net_ref is absent when the pin is on no net. */
model NetBridgePin {
  terminal_ref: StructuralIdentity;
  /** Pin designation, for reading; terminal_ref is the identity. */
  hardware_designation: string;
  net_ref?: StructuralIdentity;
}

/** A component that deliberately joins nets on the board, such as a net tie.
 * The joined nets stay separate nets: this records the intended short only.
 * At schematic level a bridge covers all its pins (all its terminals, in
 * terminal order). Which pads its board copper actually joins, island by
 * island, is a board fact this graph does not hold.
 */
model NetBridge {
  instance_ref: StructuralIdentity;
  designator: string;
  kind: NetBridgeKind;
  pins: NetBridgePin[];
  /** The distinct nets of its pins, in net order. */
  net_refs: StructuralIdentity[];
}

/** Nets joined by bridges, transitively, with the bridges that join them.
 * Only groups of two or more nets are listed, in order of their first net.
 */
model BridgedNetGroup {
  /** In net order. */
  @minItems(2) net_refs: StructuralIdentity[];
  /** The bridges joining these nets, in bridge order. */
  @minItems(1) bridge_refs: StructuralIdentity[];
  /** The designators of bridge_refs, in the same order. */
  designators: string[];
}

/** Same shape for a compiled Design or composed System. */
model StructuralDefinition {
  id: StructuralIdentity;
  instances: StructuralInstance[];
  terminals: StructuralTerminal[];
  nets: StructuralNet[];
  /** One row per bridge component of this definition, in instance order. */
  net_bridges: NetBridge[];
  /** Derived from net_bridges; a System closure has none of its own. */
  bridged_groups: BridgedNetGroup[];
}

/** Checked electrical membership, independent of source CAD and drawing data.
 * This does not replace Design B0's BOM, variants or placement carrier.
 */
@jsonSchema
@id("urn:altium-monkey:schema:structural_graph_c0")
@extension("title", "Altium Monkey shared structural graph c0")
model CompiledStructureC0 {
  schema: "altium_monkey.structural_graph.c0";
  root_definition_ref: StructuralIdentity;
  definitions: StructuralDefinition[];
  /** Projection gaps and native diagnostic context; a partial view remains useful. */
  gaps: string[];
}
