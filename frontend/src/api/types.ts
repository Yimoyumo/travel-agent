export type WorkflowStatus =
  | 'clarifying'
  | 'planning'
  | 'researching'
  | 'scheduling'
  | 'validating'
  | 'repairing'
  | 'awaiting_approval'
  | 'saving'
  | 'completed'
  | 'blocked'
  | 'cancelled'
  | 'failed'
  | string;

export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'cancelled' | string;
export type ApprovalDecision = 'approve' | 'reject' | 'cancel';
export type InformationStatus =
  | 'live_verified'
  | 'cached_fresh'
  | 'estimated'
  | 'user_provided'
  | 'stale'
  | 'unavailable'
  | 'conflicting'
  | string;
export type BookingStatus =
  | 'not_booked'
  | 'requires_external_booking'
  | 'unavailable'
  | string;

export interface DateRange {
  start_date: string;
  end_date: string;
}

export interface BudgetRange {
  currency: string;
  min_amount: number;
  max_amount: number;
}

export interface ClarificationQuestion {
  question_id: string;
  field: string;
  prompt: string;
  options: string[];
}

export interface InterruptView {
  type: string;
  request_id?: string | null;
  questions?: ClarificationQuestion[];
  approval_id?: string | null;
  action?: string | null;
  params?: Record<string, unknown> | null;
  round?: number | null;
  revision?: number | null;
}

export interface Constraints {
  origin?: string | null;
  destinations?: string[];
  date_range?: DateRange | null;
  travelers?: number | null;
  trip_days?: number | null;
  budget_range?: BudgetRange | null;
  intercity_transport?: string | null;
  local_transport?: string | null;
  interests?: string[];
  pace?: string | null;
  preferences?: string[];
}

export interface TravelRequest {
  request_id: string;
  raw_input: string;
  constraints: Constraints;
  clarification_answers?: Array<Record<string, unknown>>;
  default_assumptions?: string[];
  locale?: string;
  created_at?: string;
}

export interface BudgetLine {
  category: string;
  label: string;
  amount: number;
  quantity?: number;
  source_item_id?: string | null;
  information_status?: InformationStatus | null;
  cost_known?: boolean;
}

export interface Budget {
  currency: string;
  lines: BudgetLine[];
  total: number;
  per_person: number;
  estimated_total?: number;
  estimated_per_person?: number;
  reference_total?: number;
  reference_per_person?: number;
  limit?: number | null;
  within_budget?: boolean | null;
  notes?: string[];
  unconfirmed_count?: number;
  unconfirmed_labels?: string[];
}

export interface ItineraryItem {
  item_id: string;
  kind: string;
  title: string;
  start_at: string;
  end_at?: string | null;
  city?: string | null;
  location?: string | null;
  provider?: string | null;
  external_id?: string | null;
  evidence_ids?: string[];
  information_status: InformationStatus;
  booking_status?: BookingStatus;
  cost: number;
  cost_known?: boolean;
  currency?: string;
  source_url?: string | null;
  action_url?: string | null;
  link_type?: string;
  latitude?: number | null;
  longitude?: number | null;
  map_url?: string | null;
  notes?: string[];
}

export interface TravelLeg {
  from_item_id?: string | null;
  to_item_id?: string | null;
  from_name: string;
  to_name: string;
  mode?: string | null;
  distance_meters?: number | null;
  duration_minutes?: number | null;
  evidence_ids?: string[];
  taxi_url?: string | null;
  status?: string;
}

export interface WeatherBackup {
  day: number;
  date: string;
  weather?: string;
  backup_name?: string;
  address?: string | null;
  reason?: string;
  evidence_ids?: string[];
  source_url?: string | null;
  is_fallback_missing?: boolean;
}

export interface ItineraryDay {
  day: number;
  date: string;
  title?: string;
  items: ItineraryItem[];
  transit_legs?: TravelLeg[];
  weather_backups?: WeatherBackup[];
  notes?: string[];
}

export interface Itinerary {
  trip_id: string;
  revision: number;
  title?: string;
  origin?: string;
  destinations?: string[];
  date_range?: DateRange | null;
  days: ItineraryDay[];
  personal_map_url?: string | null;
  budget: Budget;
  assumptions?: string[];
  risks?: string[];
  pending_confirmations?: string[];
  change_reason?: string | null;
  generated_at?: string;
}

export interface ValidationIssue {
  code: string;
  message: string;
  layer: string;
  item_id?: string | null;
  evidence_ids?: string[];
  suggested_fix?: string | null;
}

export interface EvidenceGap {
  code: string;
  item_id?: string | null;
  capability?: string | null;
  description: string;
  suggested_action?: string | null;
}

export interface ValidationReport {
  status: 'pass' | 'needs_repair' | 'blocked' | string;
  revision: number;
  hard_errors: ValidationIssue[];
  warnings: ValidationIssue[];
  evidence_gaps: EvidenceGap[];
  suggested_actions: string[];
  reviewed_at?: string;
}

export interface SaveItineraryParams {
  trip_id: string;
  revision: number;
  output_dir: string;
  formats: string[];
  content_hash: string;
  overwrite_policy?: string;
}

export interface ApprovalRequest {
  approval_id: string;
  action: string;
  params: SaveItineraryParams;
  required_scope: string;
  round: number;
  requested_at?: string;
}

export interface ApprovalResponse {
  approval_id: string;
  decision: ApprovalDecision | string;
  feedback?: string | null;
  granted_scopes?: string[];
  responder?: string | null;
  responded_at?: string;
}

export interface ApprovalState {
  status: ApprovalStatus;
  request?: ApprovalRequest | null;
  response?: ApprovalResponse | null;
  feedback?: string | null;
  round: number;
  max_rounds: number;
  granted_scopes?: string[];
}

export interface NodeTrace {
  node: string;
  event?: string;
  timestamp: string;
  detail?: string | null;
}

export interface Metrics {
  llm_calls: number;
  tool_calls: number;
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
  elapsed_ms: number;
  cache_hits: number;
  cache_misses: number;
  cache_hit_rate: number;
  estimated_cost: number;
}

export interface RuntimeState {
  status: WorkflowStatus;
  next_node?: string | null;
  last_step?: string | null;
  progress: number;
  repair_count: number;
  max_repairs: number;
  approval_rounds: number;
  revision: number;
  node_trace: NodeTrace[];
  metrics: Metrics;
  updated_at?: string;
}

export interface TripView {
  trip_id: string;
  thread_id: string;
  request_id?: string | null;
  status: WorkflowStatus;
  next_node?: string | null;
  progress: number;
  revision: number;
  interrupts: InterruptView[];
  approval_status?: ApprovalStatus | null;
  request?: TravelRequest | null;
  itinerary?: Itinerary | null;
  validation?: ValidationReport | null;
  approval?: ApprovalState | null;
  runtime?: RuntimeState | null;
  evidence_count: number;
  candidate_count: number;
}

export interface TripSummary {
  trip_id: string;
  thread_id: string;
  status: WorkflowStatus;
  progress: number;
  revision: number;
  approval_status?: ApprovalStatus | null;
  title: string;
  raw_input?: string | null;
  origin?: string | null;
  destinations: string[];
  start_date?: string | null;
  end_date?: string | null;
  travelers?: number | null;
  trip_days?: number | null;
  budget_limit?: number | null;
  known_cost?: number | null;
  reference_cost?: number | null;
  currency: string;
  package_available: boolean;
  updated_at?: string | null;
}

export interface PackageFileEntry {
  path: string;
  sha256?: string;
  size_bytes?: number;
  [key: string]: unknown;
}

export interface PackageView {
  trip_id: string;
  revision?: number | null;
  available: boolean;
  output_dir: string;
  content_hash?: string | null;
  files: string[];
  manifest?: Record<string, unknown> | null;
  file_entries: PackageFileEntry[];
}

export interface TripRun {
  run_id: string;
  trip_id: string;
  thread_id: string;
  kind: 'create' | 'resume' | 'replan' | string;
  status:
    | 'queued'
    | 'running'
    | 'waiting_clarification'
    | 'waiting_approval'
    | 'succeeded'
    | 'failed'
    | 'cancelled'
    | 'interrupted'
    | string;
  current_node?: string | null;
  progress: number;
  payload?: Record<string, unknown>;
  error?: string | null;
  recoverable: boolean;
  attempt: number;
  worker_id?: string | null;
  heartbeat_at?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at: string;
}

export interface RunEventMessage {
  id: number;
  seq: number;
  run_id: string;
  trip_id: string;
  type: string;
  event?: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface ToolAvailability {
  available: boolean;
  servers?: string[];
  reason?: string | null;
  status?: string;
}

export interface ToolCallSnapshot {
  tool_name: string;
  call_count: number;
  call_failures: number;
  last_call_at: string | null;
  last_call_success_at: string | null;
  last_error: string | null;
  call_latency_ms: number | null;
  call_latency_total_ms: number;
  call_latency_avg_ms: number | null;
}

export interface ToolServerDiagnostics {
  available: boolean;
  tool_count: number;
  last_checked_at: string | null;
  last_error: string | null;
  next_retry_at: string | null;
  discovery_latency_ms: number | null;
  discovery_count: number;
  discovery_failures: number;
  call_count: number;
  call_failures: number;
  last_call_error: string | null;
  call_latency_ms: number | null;
  call_latency_avg_ms: number | null;
  tools: Record<string, ToolCallSnapshot>;
  circuit_state: string;
  circuit_failure_count: number;
  circuit_remaining_cooldown_seconds: number | null;
}

export interface ToolsStatus {
  registered: string[];
  availability: Record<string, ToolAvailability>;
  servers?: Record<string, ToolServerDiagnostics>;
}

export interface CreateTripPayload {
  raw_input: string;
  origin?: string;
  destinations?: string[];
  date_range?: DateRange;
  travelers?: number;
  budget_range?: BudgetRange;
}

export interface ResumePayload {
  decision?: ApprovalDecision;
  feedback?: string;
  approval_id?: string;
  granted_scopes?: string[];
  answers?: Record<string, unknown>;
}

export interface ReplanPayload {
  feedback?: string;
  raw_input?: string;
}
