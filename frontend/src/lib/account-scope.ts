export function isConsolidatedScope(selectedAccount: string): boolean {
  return selectedAccount === "ALL";
}

export function accountQuery(accountId: string): string {
  return accountId === "ALL" ? "" : `?account_id=${encodeURIComponent(accountId)}`;
}
