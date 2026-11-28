export interface Publication<T extends Record<string, unknown> = Record<string, unknown>> {
  id: string
  workspace_id: string
  author_id: string
  kind: string
  key: string
  title: string
  version: number
  previous_id: string | null
  created_at: number
  content: T
  input_refs: { id: string; kind: string; sha256: string; version?: number }[]
  sha256: string
  possibly_stale: boolean
  superseded_input_ids: string[]
  confirmation: { author_id: string; note: string } | null
}

export interface FigureRow {
  result_id: string
  run_id: string
  attempt_id: string
  spec_id: string
  candidate_id: string
  label: string
  series: string
  x: number
  y: number
  origin: string
  validity_status: string
}
export interface FigureContent extends Record<string, unknown> {
  definition: {
    chart: 'scatter' | 'line'
    result_ids: string[]
    x_metric_id: string
    y_metric_id: string
    x_scale: 'linear' | 'log'
    y_scale: 'linear' | 'log'
    include_unreviewed: boolean
    filters: { field: string; value: string }[]
  }
  rows: FigureRow[]
  excluded: { result_id: string; run_id: string; reason: string }[]
  x_axis: { title: string; unit: string; definition: string; reference: string }
  y_axis: { title: string; unit: string; definition: string; reference: string }
  aggregation: string
  uncertainty: string
  interpolation: string
}
export type FigurePublication = Publication<FigureContent>
export const isFigure = (p: Publication): p is FigurePublication => p.kind === 'figure'

export interface RunAttempt {
  id: string
  epoch: number
  origin: string
  execution_status: string
  collection_status: string
  parse_status: string
  validity_status: string
  review_status: string
  reason: string
  result_id: string | null
}
export interface ResearchRun {
  id: string
  title: string
  status: string
  version: number
  spec_id: string
  requester_id: string
  result_id: string | null
  attempts: RunAttempt[]
}
export interface Budget {
  planned: number
  reserved: number
  actual: number | null
  unknown_runs: number
  limit: number | null
  exceeded: boolean
}
export interface Campaign {
  id: string
  title: string
  owner_id: string
  requester_id: string
  status: string
  version: number
  manifest: Record<string, unknown>
  manifest_sha256: string
  expires_at: number
  budgets: Record<string, Budget>
  runs: ResearchRun[]
  stop_reason: string | null
}
export interface Pairing {
  id: string
  owner_id: string
  runner_id: string
  label: string
  version: number
  status: string
  online: boolean
  expired: boolean
  last_seen: number
  runner_status: string
  expires_at: number
  stop_requested_at: number | null
  stop_acknowledged_at: number | null
  manifest: { actions: string[]; profile: string; [key: string]: unknown }
  manifest_sha256: string
}
export interface Annotation {
  id: string
  author_id: string
  body: string
  figure_id: string
  selection: { kind: string; result_ids: string[]; [key: string]: unknown }
}
export interface FacilityJob {
  id: string
  run_id: string
  owner_id: string
  operation_id: string
  status: string
  raw_state: string
  version: number
  scheduler_id: string | null
  facility: string
  cluster: string
  account: string
  observation_stale: boolean
  observed_at: number | null
  collection_status: string
  cancel_requested_at: number | null
  cancellation_confirmed: boolean
  monitoring_error: string | null
}
export interface WorkingCopy {
  id: string
  label: string
  runner_id: string
  opaque_ref: string
}
export interface Preview {
  manifest: Record<string, unknown>
  manifest_sha256: string
}
