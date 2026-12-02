import { relative, resolve } from "node:path";
import ts from "typescript";

type OrderViolation = { line: number; column: number; name: string };
type TypeDeclaration = ts.InterfaceDeclaration | ts.TypeAliasDeclaration;

/** Locate top-level type declarations outside the block between imports and implementation. */
function findTypeDeclarationOrderViolations(source: ts.SourceFile): OrderViolation[] {
  const lastImport = source.statements.reduce((last, statement, index) => (_isImport(statement) ? index : last), -1);
  const firstImplementation = source.statements.findIndex(
    (statement) => !_isTypeDeclaration(statement) && !_isImport(statement) && !_isDirective(statement),
  );
  return source.statements.flatMap((statement, index) => {
    if (!_isTypeDeclaration(statement)) return [];
    if (index > lastImport && (firstImplementation < 0 || index < firstImplementation)) return [];
    const { line, character } = source.getLineAndCharacterOfPosition(statement.name.getStart(source));
    return { line: line + 1, column: character + 1, name: statement.name.text };
  });
}

function _main(): void {
  const root = resolve(import.meta.dirname, "..");
  const configPath = resolve(root, "tsconfig.json");
  const { config, error } = ts.readConfigFile(configPath, ts.sys.readFile);
  if (error) throw new Error(ts.flattenDiagnosticMessageText(error.messageText, "\n"));
  const project = ts.parseJsonConfigFileContent(config, ts.sys, root, undefined, configPath);
  if (project.errors.length) {
    throw new Error(
      project.errors.map(({ messageText }) => ts.flattenDiagnosticMessageText(messageText, "\n")).join("\n"),
    );
  }
  for (const fileName of project.fileNames) {
    const text = ts.sys.readFile(fileName);
    if (text === undefined) throw new Error(`Could not read ${fileName}`);
    const source = ts.createSourceFile(fileName, text, ts.ScriptTarget.Latest);
    const path = relative(process.cwd(), fileName);
    for (const { line, column, name } of findTypeDeclarationOrderViolations(source)) {
      console.error(`${path}:${line}:${column} Move ${name} after imports and before runtime declarations.`);
      process.exitCode = 1;
    }
  }
}

function _isImport(statement: ts.Statement): boolean {
  return ts.isImportDeclaration(statement) || ts.isImportEqualsDeclaration(statement);
}

function _isTypeDeclaration(statement: ts.Statement): statement is TypeDeclaration {
  return ts.isInterfaceDeclaration(statement) || ts.isTypeAliasDeclaration(statement);
}

function _isDirective(statement: ts.Statement): boolean {
  return ts.isExpressionStatement(statement) && ts.isStringLiteral(statement.expression);
}

if (import.meta.main) _main();

export { findTypeDeclarationOrderViolations };
