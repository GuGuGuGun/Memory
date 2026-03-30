"""Incremental AST parsing for changed Python files."""

from __future__ import annotations

import ast
from pathlib import Path

import structlog

from memory.models.graph import GraphEdge, GraphEdgeType, GraphNode, GraphNodeType
from memory.models.sync import FileChange, FileChangeType, ParseFailure, ParseResult
from memory.models.tree import (
    FileSkeleton,
    SkeletonClass,
    SkeletonFunction,
    SkeletonMethod,
)


class IncrementalASTParser:
    """Parse changed Python files into shared tree/graph contracts."""

    def __init__(
        self,
        project_root: Path | str,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self.logger = logger or structlog.get_logger("memory.sync.ast_parser")

    def parse_changes(self, changed_files: list[FileChange]) -> ParseResult:
        result = ParseResult()
        for change in changed_files:
            if change.change_type is FileChangeType.DELETED:
                result.deleted_paths.append(change.path)
                continue

            if not change.path.endswith(".py"):
                self.logger.warning(
                    "ast_parser_skip_file",
                    target=change.path,
                    phase="parse",
                    status="degraded",
                    retryable=False,
                    error_code="unsupported_language",
                    details="only Python files are parsed in Phase 5",
                )
                continue

            try:
                skeleton, nodes, edges = self._parse_python_file(change.path)
            except (OSError, SyntaxError, ValueError) as exc:
                result.failures.append(
                    ParseFailure(
                        path=change.path,
                        code="parse_failed",
                        message=str(exc),
                    )
                )
                self.logger.warning(
                    "ast_parser_parse_file",
                    target=change.path,
                    phase="parse",
                    status="degraded",
                    retryable=True,
                    error_code="parse_failed",
                    details=str(exc),
                )
                continue

            result.skeletons[change.path] = skeleton
            result.graph_nodes.extend(nodes)
            result.graph_edges.extend(edges)
        return result

    def _parse_python_file(
        self, file_path: str
    ) -> tuple[FileSkeleton, list[GraphNode], list[GraphEdge]]:
        resolved_path = self._resolve_project_path(file_path)
        source = resolved_path.read_text(encoding="utf-8")
        module_ast = ast.parse(source, filename=file_path)
        builder = _PythonModuleBuilder(file_path=file_path)
        return builder.build(module_ast)

    def _resolve_project_path(self, file_path: str) -> Path:
        candidate_path = (self.project_root / file_path).resolve()
        project_root = self.project_root.resolve()
        try:
            candidate_path.relative_to(project_root)
        except ValueError as exc:
            raise ValueError(
                f"file_path must stay within project_root: {file_path}"
            ) from exc
        return candidate_path


class _PythonModuleBuilder(ast.NodeVisitor):
    """AST visitor that emits graph/tree artifacts for one Python module."""

    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        self.skeleton = FileSkeleton()
        self.nodes: dict[str, GraphNode] = {}
        self.edges: dict[tuple[str, str, GraphEdgeType], GraphEdge] = {}
        self.defined_classes: dict[str, str] = {}
        self.defined_functions: dict[str, str] = {}
        self.current_container_id: str | None = None
        self.current_class_name: str | None = None
        self._add_node(
            GraphNode(
                id=self._module_id(self.file_path),
                type=GraphNodeType.MODULE,
                name=Path(self.file_path).stem,
                module=self.file_path,
            )
        )

    def build(
        self, module_ast: ast.Module
    ) -> tuple[FileSkeleton, list[GraphNode], list[GraphEdge]]:
        self._predeclare_module_symbols(module_ast)
        for statement in module_ast.body:
            self.visit(statement)
        return self.skeleton, list(self.nodes.values()), list(self.edges.values())

    def _predeclare_module_symbols(self, module_ast: ast.Module) -> None:
        for statement in module_ast.body:
            if isinstance(statement, ast.ClassDef):
                class_id = self._class_id(self.file_path, statement.name)
                self.defined_classes[statement.name] = class_id
                self._add_node(
                    GraphNode(
                        id=class_id,
                        type=GraphNodeType.CLASS,
                        name=statement.name,
                        module=self.file_path,
                    )
                )
                for child in statement.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        method_id = self._method_id(
                            self.file_path,
                            statement.name,
                            child.name,
                        )
                        self.defined_functions[f"{statement.name}.{child.name}"] = (
                            method_id
                        )
                        self._add_node(
                            GraphNode(
                                id=method_id,
                                type=GraphNodeType.FUNCTION,
                                name=child.name,
                                module=self.file_path,
                            )
                        )
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function_id = self._function_id(self.file_path, statement.name)
                self.defined_functions[statement.name] = function_id
                self._add_node(
                    GraphNode(
                        id=function_id,
                        type=GraphNodeType.FUNCTION,
                        name=statement.name,
                        module=self.file_path,
                    )
                )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            import_text = self._render_import(alias.name, alias.asname)
            self.skeleton.imports.append(f"import {import_text}")
            target_id = self._module_ref_id(alias.name)
            self._add_node(
                GraphNode(
                    id=target_id,
                    type=GraphNodeType.MODULE,
                    name=alias.name.split(".")[-1],
                    module=alias.name,
                )
            )
            self._add_edge(
                GraphEdge(
                    source=self._module_id(self.file_path),
                    target=target_id,
                    type=GraphEdgeType.DEPENDS_ON,
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module_name = node.module or ""
        imported_names = ", ".join(
            self._render_import(alias.name, alias.asname) for alias in node.names
        )
        self.skeleton.imports.append(
            f"from {module_name} import {imported_names}".strip()
        )
        if module_name:
            target_id = self._module_ref_id(module_name)
            self._add_node(
                GraphNode(
                    id=target_id,
                    type=GraphNodeType.MODULE,
                    name=module_name.split(".")[-1],
                    module=module_name,
                )
            )
            self._add_edge(
                GraphEdge(
                    source=self._module_id(self.file_path),
                    target=target_id,
                    type=GraphEdgeType.DEPENDS_ON,
                )
            )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        class_id = self._class_id(self.file_path, node.name)
        self.defined_classes[node.name] = class_id
        self._add_node(
            GraphNode(
                id=class_id,
                type=GraphNodeType.CLASS,
                name=node.name,
                module=self.file_path,
                docstring=ast.get_docstring(node),
                start_line=node.lineno,
                end_line=getattr(node, "end_lineno", node.lineno),
            )
        )
        self._add_edge(
            GraphEdge(
                source=self._module_id(self.file_path),
                target=class_id,
                type=GraphEdgeType.CONTAINS,
            )
        )
        skeleton_class = SkeletonClass(
            name=node.name, docstring=ast.get_docstring(node)
        )
        previous_container = self.current_container_id
        previous_class_name = self.current_class_name
        self.current_container_id = class_id
        self.current_class_name = node.name

        for base in node.bases:
            base_name = self._name_for_expr(base)
            if not base_name:
                continue
            base_id = self.defined_classes.get(base_name) or self._class_ref_id(
                base_name
            )
            if base_id.startswith("class_ref:"):
                self._add_node(
                    GraphNode(
                        id=base_id,
                        type=GraphNodeType.CLASS,
                        name=base_name,
                        module=self.file_path,
                    )
                )
            self._add_edge(
                GraphEdge(source=class_id, target=base_id, type=GraphEdgeType.INHERITS)
            )

        for statement in node.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                method = self._build_method(statement)
                skeleton_class.methods.append(method)
            self.visit(statement)

        self.skeleton.classes.append(skeleton_class)
        self.current_container_id = previous_container
        self.current_class_name = previous_class_name

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._handle_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._handle_function(node)

    def _handle_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if self.current_class_name is None:
            function_id = self._function_id(self.file_path, node.name)
            self.defined_functions[node.name] = function_id
            self.skeleton.functions.append(self._build_function(node))
            self._add_node(
                GraphNode(
                    id=function_id,
                    type=GraphNodeType.FUNCTION,
                    name=node.name,
                    module=self.file_path,
                    signature=self._build_signature(node),
                    docstring=ast.get_docstring(node),
                    start_line=node.lineno,
                    end_line=getattr(node, "end_lineno", node.lineno),
                )
            )
            self._add_edge(
                GraphEdge(
                    source=self._module_id(self.file_path),
                    target=function_id,
                    type=GraphEdgeType.CONTAINS,
                )
            )
        else:
            class_id = self.current_container_id
            if class_id is None:
                raise ValueError(
                    f"method {node.name} is missing an owning class container"
                )
            function_id = self._method_id(
                self.file_path, self.current_class_name, node.name
            )
            self.defined_functions[f"{self.current_class_name}.{node.name}"] = (
                function_id
            )
            self._add_node(
                GraphNode(
                    id=function_id,
                    type=GraphNodeType.FUNCTION,
                    name=node.name,
                    module=self.file_path,
                    signature=self._build_signature(node),
                    docstring=ast.get_docstring(node),
                    start_line=node.lineno,
                    end_line=getattr(node, "end_lineno", node.lineno),
                )
            )
            self._add_edge(
                GraphEdge(
                    source=class_id,
                    target=function_id,
                    type=GraphEdgeType.HAS_METHOD,
                )
            )

        previous_container = self.current_container_id
        self.current_container_id = function_id
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                callee_name = self._name_for_expr(child.func)
                if not callee_name:
                    continue
                target_id = self._resolve_callable_id(callee_name)
                self._add_edge(
                    GraphEdge(
                        source=function_id,
                        target=target_id,
                        type=GraphEdgeType.CALLS,
                        metadata={"call_line": child.lineno},
                    )
                )
        self.current_container_id = previous_container

    def _resolve_callable_id(self, callee_name: str) -> str:
        callee_name = self._normalize_callable_name(callee_name)
        defined_id = self.defined_functions.get(callee_name)
        if defined_id is not None:
            return defined_id
        target_id = self._function_ref_id(callee_name)
        self._add_node(
            GraphNode(
                id=target_id,
                type=GraphNodeType.FUNCTION,
                name=callee_name,
                module=self.file_path,
            )
        )
        return target_id

    def _normalize_callable_name(self, callee_name: str) -> str:
        if self.current_class_name is None:
            return callee_name

        method_prefixes = ("self.", "cls.")
        if callee_name.startswith(method_prefixes):
            return f"{self.current_class_name}.{callee_name.split('.', 1)[1]}"
        return callee_name

    def _build_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> SkeletonFunction:
        return SkeletonFunction(
            name=node.name,
            signature=self._build_signature(node),
            docstring=ast.get_docstring(node),
        )

    def _build_method(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> SkeletonMethod:
        return SkeletonMethod(
            name=node.name,
            signature=self._build_signature(node),
            docstring=ast.get_docstring(node),
        )

    @staticmethod
    def _build_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        args = [arg.arg for arg in node.args.args]
        if node.args.vararg is not None:
            args.append(f"*{node.args.vararg.arg}")
        args.extend(arg.arg for arg in node.args.kwonlyargs)
        if node.args.kwarg is not None:
            args.append(f"**{node.args.kwarg.arg}")
        returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
        return f"{prefix} {node.name}({', '.join(args)}){returns}"

    @staticmethod
    def _render_import(name: str, alias: str | None) -> str:
        return f"{name} as {alias}" if alias else name

    @staticmethod
    def _name_for_expr(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            value = _PythonModuleBuilder._name_for_expr(node.value)
            return f"{value}.{node.attr}" if value else node.attr
        return None

    def _add_node(self, node: GraphNode) -> None:
        self.nodes[node.id] = node

    def _add_edge(self, edge: GraphEdge) -> None:
        self.edges[(edge.source, edge.target, edge.type)] = edge

    @staticmethod
    def _module_id(file_path: str) -> str:
        return f"module:{file_path}"

    @staticmethod
    def _module_ref_id(module_name: str) -> str:
        return f"module_ref:{module_name}"

    @staticmethod
    def _class_id(file_path: str, class_name: str) -> str:
        return f"class:{file_path}:{class_name}"

    @staticmethod
    def _class_ref_id(class_name: str) -> str:
        return f"class_ref:{class_name}"

    @staticmethod
    def _function_id(file_path: str, function_name: str) -> str:
        return f"function:{file_path}:{function_name}"

    @staticmethod
    def _method_id(file_path: str, class_name: str, method_name: str) -> str:
        return f"method:{file_path}:{class_name}.{method_name}"

    @staticmethod
    def _function_ref_id(function_name: str) -> str:
        return f"function_ref:{function_name}"
