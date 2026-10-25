// Serialize a capture tree into a compact text block that is injected inline
// into the agent's first prompt. This is the "context injection" seam: the
// root tweet plus curated comment nodes (text + urls) become the raw material
// the agent reasons over.

function nodeToText(node, depth, lines) {
  const pad = "  ".repeat(depth);
  const author = node.author ? `${node.author}` : "unknown author";
  const text = node.tweet_text && node.tweet_text.trim() ? node.tweet_text.trim() : "(no text)";
  lines.push(`${pad}- ${author}: ${text}`);
  if (Array.isArray(node.links) && node.links.length) {
    for (const link of node.links) {
      lines.push(`${pad}  url: ${link}`);
    }
  }
  if (node.tweet_url) {
    lines.push(`${pad}  source: ${node.tweet_url}`);
  }
  if (node.notes && node.notes.trim()) {
    lines.push(`${pad}  notes: ${node.notes.trim()}`);
  }
  for (const child of node.children || []) {
    nodeToText(child, depth + 1, lines);
  }
}

export function serializeTree(tree) {
  const lines = [];
  lines.push("Here is the pending capture you are being asked about:");
  nodeToText(tree || {}, 0, lines);
  return lines.join("\n");
}
