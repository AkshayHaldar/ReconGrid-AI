interface QaMessage {
  sender: "user" | "agent";
  text: string;
  batchId?: string;
  sourceRecordId?: string | null;
}

/**
 * Chat memory to send with a question about `batchId`: messages of that batch (and the welcome
 * text, which belongs to none) plus the latest record cited in it.
 */
export function qaContext(messages: QaMessage[], batchId: string) {
  const inScope = messages.filter((m) => m.batchId === undefined || m.batchId === batchId);
  const history = inScope.map((m) => ({
    role: m.sender === "user" ? "user" : "assistant",
    content: m.text,
  }));
  const cited = [...inScope].reverse().find((m) => m.sourceRecordId);
  return { history, contextRecordId: cited?.sourceRecordId ?? null };
}
