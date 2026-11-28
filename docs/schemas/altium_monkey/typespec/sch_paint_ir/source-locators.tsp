import "@typespec/json-schema";
import "./common.tsp";

using TypeSpec.JsonSchema;
namespace Wavenumber.AltiumMonkey.SchPaintIr;

model PersistedUidLocator {
  kind: "persisted_uid";
  owner_source_key: NullableSourceKey;
  record_kind: RecordKind;
  unique_id: string;
}

model SourceOrdinalLocator {
  kind: "source_ordinal";
  owner_source_key: NullableSourceKey;
  record_kind: RecordKind;
  source_ordinal: Nat;
}
