import { Handle, Position, type NodeProps, type Node } from "@xyflow/react";
import type { GNode, KindSpec } from "./model";

export type NodeData = { node: GNode; spec?: KindSpec; status?: string; highlighted?: boolean; dim?: boolean } & Record<string, unknown>;

const PROVIDER_MARK: Record<string, string> = { aws: "AWS", azure: "AZ", gcp: "GCP", generic: "◇" };

function summary(n: GNode): string {
  const p = n.properties;
  return [p.cidr, p.zone ?? p.region].filter(Boolean).map(String).join(" · ");
}

function Badge({ status }: { status?: string }) {
  if (!status || status === "PASS") return null;
  const label = status === "FAIL" ? "!" : status === "UNKNOWN" ? "?" : status === "ACCEPTED" ? "✓" : "!";
  return <span className={`node-badge s-${status}`} title={status} aria-hidden="true">{label}</span>;
}

export function ResourceNode({ data, selected }: NodeProps<Node<NodeData>>) {
  const { node, spec, status, highlighted, dim } = data;
  return (
    <div className={`rnode role-${spec?.role ?? "unknown"} ${selected ? "sel" : ""} ${highlighted ? "hl" : ""} ${dim ? "dim" : ""} ${spec ? "" : "unknown-kind"}`}>
      <Handle type="target" position={Position.Left} />
      <div className="rnode-top">
        <span className={`prov prov-${spec?.provider ?? "x"}`}>{PROVIDER_MARK[spec?.provider ?? ""] ?? "?"}</span>
        <strong className="rnode-name">{node.name}</strong>
        <Badge status={status} />
      </div>
      <div className="rnode-sub">{spec?.label ?? `Unknown kind ${node.kind}`}{spec && !spec.exportable ? " · concept" : ""}</div>
      <div className="rnode-meta">{summary(node)}</div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

export function ContainerNode({ data, selected }: NodeProps<Node<NodeData>>) {
  const { node, spec, status, highlighted, dim } = data;
  return (
    <div className={`cnode role-${spec?.role ?? "unknown"} ${selected ? "sel" : ""} ${highlighted ? "hl" : ""} ${dim ? "dim" : ""}`}>
      <Handle type="target" position={Position.Left} />
      <div className="cnode-head">
        <span className={`prov prov-${spec?.provider ?? "x"}`}>{PROVIDER_MARK[spec?.provider ?? ""] ?? "?"}</span>
        <strong>{node.name}</strong>
        <span className="cnode-kind">{spec?.label ?? node.kind}</span>
        <span className="cnode-meta">{summary(node)}</span>
        <Badge status={status} />
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
