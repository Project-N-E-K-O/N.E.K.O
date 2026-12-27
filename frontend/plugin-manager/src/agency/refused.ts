/**
 * Whether a request was refused, by its failure: none of it is under way. Anything else may have gone wrong on the way back, also
 * where whoever stands before the host says so with a code of its own (502 `agent_unreachable`). 501: it is not passed on from there.
 */
export function refused(failure: unknown): boolean {
  const status = (failure as { response?: { status?: number } } | undefined)?.response?.status ?? 0
  return (status >= 400 && status < 500) || status === 501
}
