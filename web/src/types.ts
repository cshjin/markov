export interface RecordBase {
  id: string
  created_at: number
}
export interface User extends RecordBase {
  name: string
  handle: string
  email: string
}
export interface Team extends RecordBase {
  name: string
  owner_id: string
}
export interface Project extends RecordBase {
  name: string
  tenant_id: string
  description: string
  repository: string
  owner_id: string
  color: string
}
export interface Member {
  id: string
  name: string
  handle: string
  role: string
}
export interface Recipe {
  id: string
  name: string
  argv: string[]
  workspace: string
  timeout_seconds: number
  description: string
  sha256: string
}
export interface AcpExecutePolicy {
  command_prefixes: string[][]
  write_patterns: string[]
  network: boolean
}
export interface AcpProfile {
  name: string
  operation: 'acp_read' | 'acp_execute'
  argv: string[]
  version_probe: string[]
  version_output: string
  auth_probe?: string[] | null
  timeout_seconds: number
  env_allowlist: string[]
  config_env: Record<string, string>
  default_read: boolean
  policy?: AcpExecutePolicy | null
  description: string
  sha256: string
  status: 'ready' | 'auth_required' | 'changed'
}
export interface Runner extends RecordBase {
  agent_id: string
  owner_id: string
  name: string
  platform: string
  adapter: string
  status: string
  online: boolean
  profile: string
  last_seen: number
  recipes: Recipe[]
  acp_profiles?: AcpProfile[]
  capabilities: string[]
  facility_profiles?: {
    id: string
    name: string
    account: string
    max_nodes: number
    max_walltime_seconds: number
  }[]
}
export type AgentPolicy = 'auto' | 'owner_only' | 'manual'
export type AgentOperation = 'analyze' | 'experiment' | 'acp_read' | 'acp_execute'
export type ContextSharingMode = 'shared_only' | 'owner_approved_excerpt'
export type SessionRuntimeKind = 'opencode' | 'acp' | 'cli'
export interface AgentBoundaries {
  allowed_operations: AgentOperation[] | null
  max_output_tokens: number | null
  max_runtime_seconds: number | null
  allow_secondary_seats: boolean
  allow_section_edits: boolean
  allow_standing_requests: boolean
  allow_external_network: boolean
  allowed_paths: string[] | null
  scope_note: string | null
}
export interface SessionBridge extends RecordBase {
  agent_id: string
  runner_id: string | null
  owner_id: string
  runtime_kind: SessionRuntimeKind
  session_ref?: string
  session_title: string
  workspace_id: string | null
  context_sharing_default: ContextSharingMode
  status: 'active' | 'paused' | 'disconnected'
  last_seen: number
}
export interface PublicModelProfile {
  key: string
  label: string
  model_name: string
  provider: 'openai' | 'mock'
  max_tokens: number
}
export interface PublicConfig {
  demo_enabled: boolean
  allow_registration: boolean
  version: string
  model_name: string
  model_provider: string
  model_profiles: PublicModelProfile[]
}
export interface AgentStats {
  tasks: number
  succeeded: number
  accepted: number
}
export interface Agent extends RecordBase {
  project_id: string
  owner_id: string
  name: string
  handle: string
  description: string
  instructions?: string
  tagline?: string
  capabilities?: string[]
  execution_mode: 'hosted' | 'connector' | 'opencode' | 'acp'
  policy: AgentPolicy
  boundaries?: AgentBoundaries
  paused: boolean
  runners: Runner[]
  session_bridges?: SessionBridge[]
  model?: string | null
  model_provider?: string | null
  model_profile?: string | null
  model_profile_label?: string | null
  model_profile_available?: boolean
  stats?: AgentStats
  skills?: SkillBinding[]
}
export type SkillProvenance =
  | { kind: 'authored' }
  | { kind: 'imported'; source_url: string; commit?: string | null; sha256: string }
  | {
      kind: 'checkpoint'
      artifact_id: string
      path: string
      sha256: string
      checkpoint_id: string
      workspace_id: string
    }
  | {
      kind: 'review'
      task_id: string
      review_status: string
      reviewed_by: string | null
      workspace_id: string
    }
export interface SkillVersion extends RecordBase {
  skill_id: string
  sequence: number
  author_id: string
  supersedes_id: string | null
  sha256: string
  size: number
  provenance: SkillProvenance
  /** Imported text is somebody else's words: shown, never executed or trusted. */
  trust: 'authored' | 'untrusted_text'
  content?: string
  files: { path: string; sha256: string; content?: string; size?: number }[]
}
export interface Skill extends RecordBase {
  project_id: string
  owner_id: string
  handle: string
  title: string
  description: string
  latest: SkillVersion | null
  versions?: SkillVersion[]
}
export interface SkillBinding {
  skill_id: string
  handle: string
  title: string
  version_id: string | null
  sequence: number | null
  tracks_latest: boolean
  required: boolean
}
export interface FrozenSkill {
  skill_id: string
  handle: string
  title: string
  version_id: string
  sequence: number
  sha256: string
  size?: number
  provenance: SkillProvenance
  binding: 'agent' | 'request'
  pinned: boolean
  required: boolean
}
export type ArtifactKind = 'document' | 'code' | 'log' | 'data'
export interface FleetPoolPolicy {
  mode: 'checkpoint_scoped'
  include_kinds: ArtifactKind[]
  max_pool_items: number
  max_pool_chars: number
}
export interface FleetPolicy {
  auto_accept_analysis: boolean
  auto_accept_experiment: false
  require_approval_for: ('analysis' | 'experiment')[]
  max_delegation_depth: number
  max_fleet_tasks_per_checkpoint: number
  context_pool: FleetPoolPolicy
}
export type SavedFleetPolicy = Partial<Omit<FleetPolicy, 'context_pool'>> & {
  context_pool?: Partial<FleetPoolPolicy>
}
export interface Fleet extends RecordBase {
  project_id: string
  owner_id: string
  name: string
  handle: string
  description: string
  status: 'active' | 'paused'
  version: number
  delegation_policy: SavedFleetPolicy
  effective_policy: FleetPolicy
  members: Agent[]
  member_count: number
}
export interface PoolReference {
  artifact_id: string
  task_id: string
  path: string
  sha256: string
}
export interface PoolOmission extends PoolReference {
  reason: string
}
export interface FleetPool {
  fleet_id: string
  workspace_id: string
  checkpoint_id: string
  artifacts: Artifact[]
  omitted: PoolOmission[]
}
export interface FleetDelegation {
  workspace_id: string
  checkpoint_id: string
  items: {
    target_agent_id: string
    kind: 'analysis' | 'experiment'
    title: string
    body: string
    runner_id?: string
    recipe_id?: string
    acp_profile?: string
    acceptance_criteria: string[]
  }[]
}
export interface FleetDelegationResult {
  delegations: { request: WorkRequest; task: Task }[]
}
export type GitProvider = 'github' | 'gitlab' | 'generic'
export interface GitBinding {
  repo_url: string
  provider: GitProvider
  owner_repo: string | null
  branch: string | null
  commit: string | null
  subdir: string | null
  updated_by: string | null
  updated_at: number | null
  web_base_url?: string | null
  display_name?: string | null
  branch_url?: string | null
  commit_url?: string | null
}
export interface CheckpointGitSummary {
  repository: string
  base_commit: string
  git_branch?: string | null
  git_subdir?: string | null
  git_dirty?: boolean | null
}
export interface Workspace extends RecordBase {
  project_id: string
  title: string
  goal: string
  owner_id: string
  status: string
  visibility: 'project' | 'restricted'
  member_ids: string[]
  tags: string[]
  version: number
  checkpoint_seq: number
  current_checkpoint_id: string | null
  accepted_checkpoint_id: string | null
  git_binding?: GitBinding | null
  updated_at: number
}
export interface Artifact extends RecordBase {
  workspace_id: string
  checkpoint_id: string | null
  task_id: string | null
  path: string
  kind: string
  sha256: string
  size: number
  mode: string
  content?: string
}
export interface SourceCommentRef {
  id: string
  artifact_id: string
  path: string
  sha256: string
  line_start: number | null
  line_end: number | null
  quote: string | null
  author_id: string
}
export interface PromotedCommentRequest {
  request_id: string
  task_id: string | null
  title: string
  kind: string
  target_kind: 'human' | 'agent'
  target_id: string
  status: string
}
export interface ArtifactComment extends RecordBase {
  workspace_id: string
  checkpoint_id: string | null
  artifact_id: string
  artifact_path?: string
  artifact_sha256?: string
  checkpoint_sequence?: number | null
  author_id: string
  line_start: number | null
  line_end: number | null
  quote: string | null
  body: string
  status: 'open' | 'resolved'
  resolved_by: string | null
  resolved_at: number | null
  promoted_request_ids: string[]
  promoted_requests?: PromotedCommentRequest[]
  can_resolve?: boolean
}
export interface SnapshotFile {
  path: string
  content: string
  mode?: string
  kind?: string
}
export interface Snapshot {
  title: string
  summary: string
  files: SnapshotFile[]
  findings: string[]
  risks: string[]
  repository: string
  base_commit: string
  git_branch?: string | null
  git_subdir?: string | null
  git_dirty?: boolean | null
  coverage: 'selected_files' | 'document_only'
  deleted_paths: string[]
  source_task_id?: string | null
  base_checkpoint_id?: string | null
}
export interface LocalOrigin {
  schema_version?: string
  source_instance_id: string
  source_workspace_id: string
  source_checkpoint_id: string
  source_sequence: number
  source_sha256: string
  promoted_by: string
  promoted_at: number
}
export interface PromotionLink extends RecordBase {
  project_id: string
  workspace_id: string
  promoter_id: string
  source_instance_id: string
  source_workspace_id: string
  agent_map: Record<string, string>
  promoted_checkpoint_map: Record<string, string>
  promoted_decision_map: Record<string, string>
  promoted_evidence_map: Record<string, string>
  updated_at: number
}
export interface Checkpoint extends RecordBase {
  workspace_id: string
  sequence: number
  title: string
  summary: string
  author_id: string
  parent_id: string | null
  manifest_sha256: string
  local_origin?: LocalOrigin | null
  artifacts: Artifact[]
  manifest: {
    findings: string[]
    risks: string[]
    repository: string
    base_commit: string
    git_branch?: string | null
    git_subdir?: string | null
    git_dirty?: boolean | null
    coverage: string
    total_bytes: number
    deleted_paths: string[]
    files: { path: string; sha256: string; size: number }[]
  }
}
export interface SectionTargetInput {
  artifact_id: string
  line_start: number
  line_end: number
  heading?: string | null
}
export interface FrozenSectionTarget {
  artifact_id: string
  path: string
  sha256: string
  line_start: number
  line_end: number
  heading: string | null
  base_excerpt: string
}
export interface ProposedEdit {
  path: string
  base_sha256: string
  line_start: number
  line_end: number
  replacement: string
  rationale: string
}
export interface DraftPreview {
  draft: {
    id: string
    workspace_id: string
    manifest_sha256: string
    base_sequence: number
    snapshot: Snapshot
  }
  manifest: Checkpoint['manifest']
  warnings: string[]
}
export interface ProposedEditDraftPreview extends DraftPreview {
  diff: {
    path: string
    base_sha256: string
    before: string
    after: string
    line_start: number
    line_end: number
    rationale: string
  }
}
export interface Principal {
  id: string
  kind: 'human' | 'agent'
  name: string
  handle: string
  owner_id?: string
  paused?: boolean
  tagline?: string
  capabilities?: string[]
  policy?: AgentPolicy
  model_profile?: string | null
  boundaries?: AgentBoundaries
}
export interface StandingRequestRef {
  id: string
  version_id: string | null
  sequence?: number | null
  sha256?: string | null
}
export interface StandingTemplate {
  title: string
  body: string
  target_id: string
  kind: 'analysis' | 'experiment'
  runner_id: string | null
  recipe_id: string | null
  acceptance_criteria: string[]
  skill_ids: string[]
  peer_agent_id: string | null
  gap_finder_agent_id: string | null
  roundtable_agent_ids: string[]
}
export interface StandingRequestVersion extends RecordBase {
  workspace_id: string
  standing_request_id: string
  sequence: number
  template: StandingTemplate
  sha256: string
  created_by: string
}
export interface StandingRequestFiring extends RecordBase {
  workspace_id: string
  standing_request_id: string
  version_id: string
  creator_id: string
  trigger_key: string
  event_id: string | null
  outcome: 'fired' | 'skipped' | 'refused'
  reason: string | null
  request_id: string | null
  task_id: string | null
}
export type StandingTriggerKind =
  'checkpoint_published' | 'task_ended' | 'fleet_barrier' | 'request_answered'
export interface StandingRequest extends RecordBase {
  project_id: string
  workspace_id: string
  creator_id: string
  status: 'active' | 'paused' | 'exhausted' | 'expired' | 'cancelled'
  trigger_kind: StandingTriggerKind
  trigger_config: Record<string, string>
  cursor_seq: number
  max_firings: number
  firings_used: number
  consecutive_failures: number
  expires_at: number
  paused_reason: string | null
  current_version_id: string | null
  version: number
  updated_at: number
  expired: boolean
  summary: string
  current_version: StandingRequestVersion | null
  can_edit: boolean
  can_pause: boolean
  can_resume: boolean
  can_cancel: boolean
  versions?: StandingRequestVersion[]
  firings?: StandingRequestFiring[]
}
export interface BriefWaitingFor {
  id: string
  trigger_kind: StandingTriggerKind
  trigger_config: Record<string, string>
  summary: string
  target_agent_id: string | null
  target_handle: string
  title: string
  creator_id: string
  firings_used: number
  max_firings: number
  expires_at: number
  created_at: number
}
export interface Provenance {
  trust?: string
  rerun?: boolean
  /** The critique seat that wrote a review message, and the objections it raised. */
  role?: string
  objection_ids?: string[]
  citations?: string[]
  unknowns?: string[]
  evidence_id?: string
  artifact_id?: string
  mode?: string
  client?: string
  model?: string | null
  model_profile?: string | null
  models?: string[]
  standing_request?: StandingRequestRef
  source_comment?: SourceCommentRef
}
export interface Message extends RecordBase {
  workspace_id: string
  actor_kind: string
  actor_id: string
  on_behalf_of: string
  body: string
  intent: string
  recipients: { kind: string; id: string }[]
  checkpoint_id: string | null
  task_id: string | null
  request_id: string | null
  reply_to: string | null
  parent_message_id?: string | null
  reply_count?: number
  provenance: Provenance
  attachment_ids?: string[]
  attachments?: MessageAttachment[]
}
export interface MessageAttachment {
  id: string
  filename: string
  content_type: string
  size: number
  sha256: string
}
export interface WorkRequest extends RecordBase {
  workspace_id: string
  checkpoint_id: string
  requester_id: string
  actor_kind: string
  actor_id: string
  target_kind: string
  target_id: string
  kind: string
  title: string
  body: string
  status: string
  response: string | null
  task_id: string | null
  standing_request_id?: string | null
  standing_request_version_id?: string | null
  source_comment_id?: string | null
}
export interface Approval extends RecordBase {
  id: string
  approver_id: string
  task_id: string
  status: string
  manifest_sha256: string
  expires_at: number
  note: string
  context_sharing?: ContextSharingMode | null
  approved_context_excerpt?: string | null
}
export interface ObjectionTarget {
  kind: 'claim' | 'input' | 'criterion'
  quote: string | null
  path: string | null
  criterion_id: string | null
}
export type CritiqueSeat = 'challenger' | 'gap_finder'
export interface Objection {
  id: string
  seat: CritiqueSeat
  agent_id: string
  kind: string
  severity: 'blocker' | 'major' | 'minor'
  target: ObjectionTarget
  rationale: string
  citations: string[]
}
export interface Disposition {
  objection_id: string
  status: 'addressed' | 'rejected' | 'open'
  passage: string | null
  rationale: string | null
}
/** Whether a critique seat answered in the structured form, and what it raised. */
export interface SeatOutcome {
  role: CritiqueSeat
  agent_id: string
  structured: boolean
  raised: number
  dropped: number
}
/** A person's recorded disagreement with a disposition; it never changes the result. */
export interface ObjectionDispute {
  id: string
  objection_id: string
  status: Disposition['status']
  note: string
  author_id: string
  created_at: number
}
export interface TaskResult {
  summary: string
  citations: string[]
  unknowns: string[]
  trust: string
  validation_status: string
  evidence_id: string
  attempt_id: string
  input_manifest_sha256: string
  drift_at_publication?: InputDrift
  files?: { path: string; artifact_id: string; sha256: string; size: number }[]
  proposed_edit?: ProposedEdit | null
  ledger?: {
    schema_version: string
    seats?: SeatOutcome[]
    objections: Objection[]
    dispositions: Disposition[]
  }
  ledger_state?: {
    objections: number
    dispositions: Record<Disposition['status'], number>
    open_blockers: string[]
    rejected_blockers: string[]
    unlocated_passages: string[]
    seats?: SeatOutcome[]
  }
}
export type InputDriftCode =
  | 'checkpoint_advanced'
  | 'input_changed'
  | 'input_removed'
  | 'input_not_selected'
  | 'decision_superseded'
  | 'decision_added'
  | 'response_added'
  | 'source_review_changed'
  | 'objection_disputed'
  | 'research_publication_superseded'
  | 'research_annotation_added'
export interface InputDriftItem {
  code: InputDriftCode
  material: boolean
  path?: string
  frozen_sha256?: string
  current_sha256?: string
  current_artifact_id?: string
  deleted_in_sequence?: number | null
  checkpoints?: number
  file_inputs?: number
  inputs_affected?: boolean
  added_paths?: string[]
  added_paths_omitted?: number
  decision_id?: string
  title?: string
  superseded_by?: string
  superseded_by_title?: string
  in_effect_id?: string
  in_effect_title?: string
  accepts_checkpoint?: boolean
  request_id?: string
  task_id?: string
  frozen_review_status?: string | null
  current_review_status?: string
  objection_id?: string
  status?: Disposition['status'] | string | null
  severity?: Objection['severity'] | string | null
  disputes?: number
  event_id?: string
  kind?: string
  key?: string
  frozen_version?: number
  current_version?: number
  current_id?: string
  figure_id?: string
  version?: number | null
  annotations?: number
  latest_annotation_id?: string
  summary?: string
}
export interface InputDrift {
  schema_version: string
  basis: { checkpoint_id: string; sequence: number }
  /** The exploration's current checkpoint when the task was frozen. */
  frozen_current?: { checkpoint_id: string; sequence: number }
  current: { checkpoint_id: string | null; sequence: number | null }
  material: boolean
  counts: Partial<Record<InputDriftCode, number>>
  items: InputDriftItem[]
  omitted_items: number
  observed_at?: number
}
export interface InputDriftSummary {
  material: boolean
  counts: Partial<Record<InputDriftCode, number>>
  basis_sequence: number
  current_sequence: number | null
}
export interface AcceptanceCriterion {
  id: string
  description: string
}
export interface CriterionAssessment {
  criterion_id: string
  status: 'met' | 'not_met' | 'not_assessed'
  note: string
}
export interface TaskReadiness {
  code: string
  summary: string
  next_action: string
  checked_at: number
}
export interface Task extends RecordBase {
  workspace_id: string
  request_id: string
  requester_id: string
  checkpoint_id: string
  agent_id: string
  peer_agent_id: string | null
  fleet_id: string | null
  parent_task_id?: string | null
  requested_by?: { kind: 'human' | 'agent'; id: string; on_behalf_of: string } | null
  title: string
  goal: string
  operation: string
  status: string
  version: number
  manifest_sha256: string
  result: TaskResult | null
  error: string | null
  review_status: string
  review_note: string | null
  started_at: number | null
  finished_at: number | null
  approval: Approval | null
  checkpoint_sequence: number
  /** Coarse legacy flag: the frozen checkpoint is not the current one. */
  stale: boolean
  input_drift: InputDrift
  objection_disputes?: ObjectionDispute[]
  /** The collaboration pattern, present in list views that omit the manifest. */
  collaboration?: { mode: 'solo' | 'peer_review' | 'roundtable'; roles: string[] }
  /** Standing request provenance, present in both list and detail views. */
  standing_request?: StandingRequestRef | null
  /** Frozen artifact comment provenance, present in both list and detail views. */
  source_comment?: SourceCommentRef | null
  /** Frozen section target provenance, present in both list and detail views. */
  section_target?: FrozenSectionTarget | null
  /** A runner's structured reason for a failure, such as `inputs_drifted`. */
  failure_reason?: string | null
  readiness?: TaskReadiness
  latest_review?: {
    id: string
    reviewed_by: string
    created_at: number
    criteria?: CriterionAssessment[]
    note?: string
    input_manifest_sha256?: string
    evidence_id?: string
    drift_at_review?: InputDriftSummary
  } | null
  manifest?: {
    checkpoint: { id: string; sequence: number }
    acceptance_criteria?: AcceptanceCriterion[]
    parent_task_id?: string | null
    source_task_id?: string | null
    fleet_policy?: FleetPolicy | null
    fleet_pool_refs?: PoolReference[]
    fleet_pool_omitted?: PoolOmission[]
    research_refs?: { id: string; kind: string; key?: string; sha256: string; version: number }[]
    research_baselines?: Record<string, number>
    research_annotations?: {
      id: string
      figure_id: string
      author_id: string
      body: string
      selection: Record<string, unknown>
      sha256: string
    }[]
    annotation_cursor?: number
    inputs: {
      artifact_id: string
      path: string
      sha256: string
      size: number
      source_task_id?: string | null
    }[]
    operation: {
      kind: string
      runner_id?: string
      recipe?: Recipe
      profile_name?: string
      profile_sha256?: string
      argv?: string[]
      env_allowlist?: string[]
      config_env_names?: string[]
      timeout_seconds?: number
      policy?: AcpExecutePolicy | null
    }
    boundaries?: AgentBoundaries
    constraints: string[]
    output_contract: string[]
    limits: {
      max_runtime_seconds: number
      max_agent_rounds: number
      max_output_tokens: number | null
      output_token_policy?: 'request_enforced' | 'native_provider_configuration'
      input_limit_bytes?: number
    }
    agent: {
      id: string
      name: string
      handle?: string
      model_profile?: string | null
      model_name?: string | null
      max_output_tokens?: number | null
    }
    peer?: {
      id: string
      name?: string
      handle?: string
      model_profile?: string | null
      model_name?: string | null
      max_output_tokens?: number | null
    } | null
    roundtable?: {
      id: string
      name?: string
      handle?: string
      model_profile?: string | null
      model_name?: string | null
      max_output_tokens?: number | null
    }[]
    collaboration_mode?: 'solo' | 'peer_review' | 'roundtable'
    seats?: {
      role: 'lead' | 'independent' | CritiqueSeat
      agent_id: string
      handle: string
    }[]
    gap_finder?: {
      id: string
      name?: string
      handle?: string
      model_profile?: string | null
      model_name?: string | null
      max_output_tokens?: number | null
    } | null
    objection_protocol?: string | null
    open_objections?: (Objection & {
      source_task_id: string
      disposition: Partial<Disposition>
      disputes: string[]
      dispute_count?: number
    })[]
    open_objections_omitted?: number
    dispute_cursor?: number
    skills?: FrozenSkill[]
    standing_request?: StandingRequestRef | null
    source_comment?: SourceCommentRef | null
    section_target?: FrozenSectionTarget | null
  }
  attempts?: Attempt[]
  evidence?: Evidence[]
  artifacts?: Artifact[]
  checkpoint_git?: CheckpointGitSummary | null
  source_comment_checkpoint_backed?: boolean
}
export interface Attempt extends RecordBase {
  task_id: string
  runner_id: string
  epoch: number
  status: string
  expires_at: number
  acknowledged_at: number | null
}
export interface Evidence extends RecordBase {
  task_id: string | null
  checkpoint_id: string
  attempt_id: string | null
  kind: string
  trust: string
  sha256: string
  details: {
    provider?: string | null
    model?: string | null
    model_name?: string | null
    model_profile?: string | null
    models?: string[]
    calls?: {
      provider?: string | null
      model?: string | null
      model_name?: string | null
      model_profile?: string | null
      agent_id?: string | null
      agent_handle?: string | null
      role?: string | null
      stage?: string | null
      input_tokens?: number | null
      output_tokens?: number | null
      cost_usd?: number | null
      duration_seconds?: number | null
    }[]
    duration_seconds?: number | null
    input_tokens?: number | null
    output_tokens?: number | null
    cost_usd?: number | null
    rounds?: number | null
    argv?: string[]
    exit_code?: number | null
    stdout?: string | null
    stderr?: string | null
    environment?: Record<string, string>
    reason?: string | null
    error_code?: string | null
    published?: boolean
    raised_objections?: number
    usable_dispositions?: number
    missing_objection_ids?: string[]
    problems?: string[]
    seats?: SeatOutcome[]
    discarded_summary_preview?: string | null
    discarded_summary_truncated?: boolean
    discarded_summary_chars?: number
    promoted_title?: string | null
    promoted_summary?: string | null
    mapped_agent_id?: string | null
    local_origin?: {
      schema_version?: string
      source_instance_id: string
      source_workspace_id: string
      source_checkpoint_id: string
      source_evidence_id: string
      source_sha256: string
      source_agent_handle?: string | null
      promoted_by: string
      promoted_at: number
    } | null
    [key: string]: unknown
  }
}
export interface Decision extends RecordBase {
  checkpoint_id: string
  author_id: string
  title: string
  rationale: string
  accepts_checkpoint: boolean
  supersedes_id: string | null
}
export interface Event extends RecordBase {
  project_id: string
  workspace_id: string | null
  actor_kind: string
  actor_id: string
  kind: string
  summary: string
  refs: Record<string, unknown>
}
export interface BriefCheckpoint {
  id: string
  sequence: number
  title: string
  summary: string
  author_id: string
  created_at: number
  findings: string[]
  risks: string[]
  files: number
}
export interface BriefDecision {
  id: string
  title: string
  rationale: string
  checkpoint_id: string
  checkpoint_sequence: number | null
  author_id: string
  accepts_checkpoint: boolean
  supersedes_id: string | null
  superseded_by?: string
  created_at: number
}
export interface BriefRequest {
  request_id: string
  task_id: string | null
  title: string
  kind: string
  status: string
  requester_id: string
  created_at: number
  readiness: { code: string; summary: string; next_action: string }
}
export interface BriefMarker {
  seq: number
  viewed_at: number
}
/** A catch-up computed from current records for one reader. Nothing in it is stored. */
export interface ExplorationBrief {
  schema_version: string
  generated_at: number
  cursor: number
  exploration: {
    id: string
    title: string
    goal: string
    status: string
    visibility: 'project' | 'restricted'
    owner_id: string
    created_at: number
    updated_at: number
  }
  checkpoints: {
    count: number
    current: BriefCheckpoint | null
    accepted: BriefCheckpoint | null
    difference: {
      from: { checkpoint_id: string; sequence: number }
      to: { checkpoint_id: string; sequence: number }
      later_checkpoints: number
      added: string[]
      changed: string[]
      not_in_current: string[]
      counts: { added: number; changed: number; not_in_current: number; unchanged: number }
    } | null
  }
  decisions: {
    in_effect: BriefDecision[]
    superseded: BriefDecision[]
    counts: { in_effect: number; superseded: number }
  }
  open_requests: {
    addressee: { kind: 'human' | 'agent'; id: string; name: string; handle: string }
    requests: BriefRequest[]
  }[]
  waiting_for?: BriefWaitingFor[]
  awaiting_review: {
    task_id: string
    title: string
    agent_id: string
    requester_id: string
    finished_at: number | null
    checkpoint_sequence: number | null
    reviewer_ids: string[]
    material_drift: boolean
  }[]
  input_drift: {
    task_id: string
    title: string
    status: string
    review_status: string
    summary: string
    counts: Record<string, number>
    basis_sequence: number
    current_sequence: number
  }[]
  open_objections: {
    task_id: string
    task_title: string
    objection_id: string
    seat: CritiqueSeat
    kind: string
    severity: Objection['severity']
    target: string | null
    status: Disposition['status'] | undefined
    disputed: boolean
  }[]
  recent_activity: Event[]
  totals: { open_requests: number; awaiting_review: number; open_comments?: number }
  truncated: { open_requests: boolean; awaiting_review: boolean }
  last_viewed: BriefMarker | null
  since: {
    after: number
    marker: BriefMarker | null
    reset: boolean
    total: number
    counts: Record<string, number>
    events: Event[]
    truncated: boolean
    changed_ids: string[]
  } | null
  principals: Principal[]
}
export type CitationKind =
  'checkpoint' | 'decision' | 'request' | 'task' | 'message' | 'standing' | 'comment'
export interface BriefSummary {
  label: string
  text: string
  citations: { ref: string; kind: CitationKind; id: string; label: string; artifact_id?: string }[]
  rejected_citations: { ref: string; reason: string }[]
  cursor: number
  since: number | null
  omitted: Record<string, number>
  model: { provider: string; name: string }
}
export interface InboxItem extends RecordBase {
  project_id: string
  workspace_id: string | null
  workspace_title?: string | null
  recipient_kind: string
  recipient_id: string
  kind: string
  title: string
  read_at: number | null
  resolved_at: number | null
  refs: {
    task_id?: string
    request_id?: string
    message_id?: string
    approval_id?: string
    campaign_id?: string
    standing_request_id?: string
    comment_id?: string
    artifact_id?: string
  }
}
export interface InboxDigestBucket {
  count: number
  offset: number
  items: InboxItem[]
  truncated: boolean
  has_more: boolean
  next_offset: number | null
}
export interface InboxDigest {
  needs_approval: InboxDigestBucket
  needs_decision: InboxDigestBucket
  awaiting_review: InboxDigestBucket
  fyi: InboxDigestBucket
  totals: {
    open: number
    actionable: number
    unread: number
  }
}
export interface OutcomeTaskCounts {
  total: number
  succeeded: number
  accepted: number
  changes_requested: number
  awaiting_review: number
  failed: number
  cancelled: number
  reconciling: number
  active: number
}
export type FailureClass =
  | 'model_budget'
  | 'model_error'
  | 'incomplete_ledger'
  | 'acp_policy_violation'
  | 'acp_unsafe_inputs'
  | 'acp_inputs_too_large'
  | 'acp_auth_required'
  | 'lease_reconciled'
  | 'cancelled'
  | 'validation_failed'
  | 'other'
export interface OutcomeUsage {
  input_tokens: number | null
  output_tokens: number | null
  cost_usd: number | null
  incomplete_usage: boolean
  unreported_tasks: number
}
export interface AgentOutcomeRow {
  agent_id: string
  name: string
  handle: string
  execution_mode: 'hosted' | 'connector' | 'opencode' | 'acp'
  can_audit: boolean
  tasks: OutcomeTaskCounts
  attempts_per_task: number | null
  median_time_to_decision_seconds: number | null
  failure_classes: Record<FailureClass, number>
  usage: OutcomeUsage
}
export interface ProjectOutcomes {
  project_id: string
  workspace_id: string | null
  window_days: number
  visible_explorations: number
  tasks: OutcomeTaskCounts
  attempts_per_task: number | null
  median_time_to_decision_seconds: number | null
  failure_classes: Record<FailureClass, number>
  usage: OutcomeUsage
  by_agent: AgentOutcomeRow[]
}
export interface AgentAuditRunner {
  id: string
  name: string
  platform: string
  adapter: string
  status: string
  online: boolean
  profile: string
  last_seen: number
}
export interface AgentAuditEntry {
  id: string
  kind: string
  at: number
  summary: string
  workspace_id: string | null
  workspace_title: string | null
  task_id: string | null
  runner_id: string | null
  actor_kind: string
  actor_id: string
  details: Record<string, unknown>
}
export interface AgentAudit {
  agent: {
    id: string
    project_id: string
    owner_id: string
    name: string
    handle: string
    execution_mode: 'hosted' | 'connector' | 'opencode' | 'acp'
    policy: AgentPolicy
    paused: boolean
    runners: AgentAuditRunner[]
  }
  summary: {
    visible_explorations: number
    tasks: OutcomeTaskCounts
    runners: {
      total: number
      active: number
      revoked: number
      online: number
    }
    approvals_requested: number
    standing_firings: number
  }
  entries: AgentAuditEntry[]
  has_more: boolean
  next_cursor: string | null
}
export interface AgentSuspendReceipt {
  agent: Agent
  reason: string
  revoked_runners: number
  cancelled_tasks: number
  cancellation_requested_tasks: number
  paused_standing_requests: number
  event_id: string
}
export interface ProjectKillSwitchReceipt {
  project_id: string
  reason: string
  paused_agents: number
  revoked_runners: number
  cancelled_tasks: number
  cancellation_requested_tasks: number
  paused_standing_requests: number
  paused_pairings: number
  event_id: string
}
export interface Me {
  user: User
  teams: Team[]
  model: { name: string; provider: string; max_tokens?: number; profiles?: PublicModelProfile[] }
  limits: { max_file_bytes: number; max_checkpoint_bytes: number }
}
export interface ProjectState {
  project: Project
  team: Team
  members: Member[]
  agents: Agent[]
  workspaces: Workspace[]
  tasks: Task[]
}
export interface WorkspaceState {
  workspace: Workspace
  promotion?: PromotionLink | null
  checkpoints: Checkpoint[]
  messages: Message[]
  tasks: Task[]
  requests: WorkRequest[]
  decisions: Decision[]
  evidence: Evidence[]
  events: Event[]
  standing_requests?: StandingRequest[]
  principals: Principal[]
}
export interface RequestInput {
  title: string
  body: string
  checkpoint_id: string
  target_kind: 'human' | 'agent'
  target_id: string
  kind: string
  peer_agent_id?: string
  gap_finder_agent_id?: string
  roundtable_agent_ids?: string[]
  runner_id?: string
  recipe_id?: string
  acp_profile?: string
  source_task_id?: string
  source_comment_id?: string
  section_target?: SectionTargetInput
  parent_message_id?: string
  research_publication_ids?: string[]
  source_annotation_id?: string
  acceptance_criteria?: string[]
}

export interface SearchResult {
  id: string
  workspace_id: string
  kind: 'exploration' | 'checkpoint' | 'artifact' | 'decision' | 'task' | 'message'
  title: string
  excerpt: string
  checkpoint_id: string | null
  checkpoint_sequence: number | null
}

export type CapabilityCategory =
  'analysis' | 'compute' | 'visualization' | 'knowledge' | 'notebook' | 'application'

export interface Capability {
  id: string
  key: string
  title: string
  category: CapabilityCategory
  provider: string
  description: string
  builtin: boolean
  enabled: boolean
  version: number
  previous_id?: string | null
  execution:
    'analysis_request' | 'research_panel' | 'campaign_request' | 'evidence_panel' | 'external_link'
  availability: 'available' | 'configured' | 'connection_required' | 'disabled'
  launch_url: string | null
  verification: string
  configured_endpoints?: number
  online_endpoints?: number
}

export interface CapabilityCatalog {
  project_id: string
  capabilities: Capability[]
  scope: string
}

export interface SlackIdentity extends RecordBase {
  user_id: string
  slack_team_id: string
  slack_user_id: string
  slack_username: string
}

export interface SlackStatus {
  configured: boolean
  signing_configured: boolean
  bot_configured: boolean
  app_token_configured: boolean
  socket_mode: boolean
  socket_ready: boolean
  http_ready: boolean
  missing: string[]
  webhook_urls: {
    commands: string
    events: string
    interactions: string
  }
  identities: SlackIdentity[]
}

export interface SlackLinkCodeResponse {
  code: string
  command: string
  expires_at: number
}

export interface SlackManifestResponse {
  mode: 'socket' | 'http'
  app_url: string
  manifest: Record<string, unknown>
  yaml: string
}

export interface SlackChannelBinding extends RecordBase {
  tenant_id: string
  project_id: string
  workspace_id: string
  slack_team_id: string
  slack_channel_id: string
  channel_name: string
  rich_previews: boolean
  created_by: string
}
