import type { DatabaseResource } from "../../api/databaseApi";
import { postgresEngine } from "./postgres";
import { starrocksEngine } from "./starrocks";
import type { DatabaseEngine } from "./types";

const engines: Record<DatabaseResource["kind"], DatabaseEngine> = {
  postgres: postgresEngine,
  starrocks: starrocksEngine,
};

function databaseEngine(kind: DatabaseResource["kind"]): DatabaseEngine {
  if (!Object.hasOwn(engines, kind)) throw new Error("Unsupported database engine");
  return engines[kind];
}

export type { DatabaseEngine } from "./types";

export { databaseEngine };
