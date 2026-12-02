export interface User {
  id: string;
  email: string;
  full_name: string;
  mfa_enabled: boolean;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export interface QuestionBank {
  id: string;
  name: string;
  description: string;
  owner_id: string;
  created_at: string;
  has_exams?: boolean;
  question_count?: number;
}

export interface Topic {
  id: string;
  name: string;
  description: string;
  owner_id: string;
  created_at: string;
}

export interface QuestionOption {
  id: string;
  text: string;
  is_correct: boolean;
  order: number;
}

export interface Question {
  id: string;
  text: string;
  question_type: 'single_choice' | 'multiple_choice' | 'open' | 'true_false';
  time_seconds: number;
  topic_id?: string | null;
  topic_name?: string | null;
  image_url?: string;
  options: QuestionOption[];
  used_in_exam?: boolean;
}

export interface PaginatedQuestions {
  items: Question[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface QuestionBackupRestoreResult {
  imported_count: number;
  deleted_count: number;
  skipped_count: number;
  errors: string[];
}

export interface Exam {
  id: string;
  title: string;
  description: string;
  mode: 'simulation' | 'real';
  status: string;
  total_score: number;
  /** Nota mínima para aprobar, en puntos (escala de total_score). */
  passing_score: number;
  /** passing_score expresado como % del puntaje total. */
  passing_percentage: number;
  question_count: number;
  closes_at: string;
  starts_at: string;
  random_selection: boolean;
  enforce_question_time: boolean;
  duration_minutes?: number | null;
  require_camera: boolean;
  require_attempt_video: boolean;
  max_attempts: number;
  attempt_policy: 'flexible' | 'sequential';
  proctoring_sensitivity: number;
  attempt_cooldown_enabled: boolean;
  attempt_cooldown_seconds: number;
  question_bank_id: string;
  bank_configs?: ExamBankConfig[];
  has_attempts?: boolean;
}

export interface ExamBankConfig {
  question_bank_id: string;
  question_count: number;
}

export interface ExamSession {
  attempt: {
    id: string;
    exam_id: string;
    status: string;
    attempt_number?: number;
    started_at?: string;
    score?: number;
    fraud_score: number;
  };
  exam: Exam;
  questions: Question[];
  total_time_seconds: number;
  remaining_seconds: number;
  saved_answers?: SavedAnswer[];
  current_question_index?: number;
  locked_question_ids?: string[];
  question_remaining_seconds?: number | null;
  resumed?: boolean;
}

export interface SavedAnswer {
  question_id: string;
  selected_option_ids: string[];
  open_text?: string | null;
}

export interface Invitation {
  id: string;
  invitee_email: string;
  token: string;
  status: string;
  sent_at: string | null;
  created_at: string | null;
  attempt_status: string;
  attempts_completed?: number;
  attempts_total?: number;
  invite_link: string;
  /** Cámara exigida a este invitado aunque el examen no la tenga habilitada. */
  require_camera?: boolean;
  /** Cámara efectiva para el invitado (examen o invitación). */
  camera_required?: boolean;
}

export interface ExamReport {
  exam_id: string;
  exam_title: string;
  total_score: number;
  question_count?: number;
  individual_reports: IndividualReport[];
  summary: {
    total_invitees: number;
    completed: number;
    average_score: number;
    highest_score: number;
    lowest_score: number;
    average_correct_answers?: number;
    average_incorrect_answers?: number;
  };
}

export interface IndividualReport {
  attempt_id: string;
  attempt_number: number;
  attempts_used?: number;
  invitee_email: string;
  invitee_full_name: string;
  score: number | null;
  total_score: number;
  percentage: number;
  status: string;
  fraud_score: number;
  proctoring_events_count: number;
  answers_count: number;
  correct_answers_count?: number;
  incorrect_answers_count?: number;
  started_at: string | null;
  submitted_at: string | null;
  is_final_score?: boolean;
}

export interface AttemptAnswerDetail {
  question_id: string;
  order: number;
  question_text: string;
  question_type: string;
  selected_options: string[];
  correct_options: string[];
  open_text: string | null;
  is_correct: boolean | null;
  points_earned: number;
  max_points: number;
  answered: boolean;
}

export interface AttemptSnapshot {
  id: string;
  snapshot_type: 'start' | 'progress';
  image_url: string;
  captured_at: string | null;
}

export interface IntegrityEventDetail {
  id: string;
  event_type: string;
  confidence: number;
  metadata?: Record<string, unknown>;
  created_at: string | null;
}

export interface AttemptAnswersReport {
  attempt_id: string;
  invitee_email: string;
  invitee_full_name: string;
  exam_title: string;
  score: number | null;
  total_score: number;
  answers: AttemptAnswerDetail[];
  snapshots?: AttemptSnapshot[];
  video_url?: string | null;
  require_attempt_video?: boolean;
  require_camera?: boolean;
  fraud_score?: number;
  integrity_events?: IntegrityEventDetail[];
}

export interface WhiteboardSummary {
  id: string;
  name: string;
  background_color: string;
  thumbnail?: string | null;
  created_at: string;
  updated_at: string;
}

export interface Whiteboard extends WhiteboardSummary {
  // Elementos vectoriales de la pizarra; la forma concreta se define en features/whiteboards.
  content: Record<string, unknown>[];
}

export interface CreateWhiteboardPayload {
  name: string;
  background_color?: string;
}

export interface UpdateWhiteboardPayload {
  name?: string;
  background_color?: string;
  content?: Record<string, unknown>[];
  thumbnail?: string | null;
}

/** Estadísticas grupales del examen (dashboard del docente). */
export interface ExamAnalytics {
  exam_id: string;
  exam_title: string;
  total_score: number;
  question_count: number;
  passing_score: number;
  pass_percentage: number;
  generated_at: string;
  summary: ExamAnalyticsSummary;
  answer_breakdown: ExamAnswerBreakdown;
  score_distribution: ExamScoreBucket[];
  topics: ExamTopicStat[];
  questions: ExamQuestionStat[];
  ranking: ExamRankingRow[];
  integrity: ExamIntegrityStat;
}

export interface ExamAnalyticsSummary {
  invited: number;
  started: number;
  finished: number;
  in_progress: number;
  not_started: number;
  participation_rate: number;
  average_score: number | null;
  average_percentage: number | null;
  median_percentage: number | null;
  std_dev_percentage: number | null;
  highest_percentage: number | null;
  lowest_percentage: number | null;
  pass_count: number;
  fail_count: number;
  pass_rate: number;
  average_duration_seconds: number | null;
}

export interface ExamAnswerBreakdown {
  correct: number;
  incorrect: number;
  unanswered: number;
  pending: number;
}

export interface ExamScoreBucket {
  label: string;
  min: number;
  max: number;
  count: number;
}

export interface ExamAnswerCounts {
  presented: number;
  correct: number;
  incorrect: number;
  unanswered: number;
  pending: number;
  correct_rate: number;
}

export interface ExamTopicStat extends ExamAnswerCounts {
  topic_id: string | null;
  topic_name: string;
  question_count: number;
  points_earned: number;
  points_possible: number;
  score_rate: number;
}

export interface ExamQuestionOptionStat {
  option_id: string;
  text: string;
  is_correct: boolean;
  count: number;
}

export interface ExamQuestionStat extends ExamAnswerCounts {
  question_id: string;
  text: string;
  question_type: string | null;
  topic_name: string;
  discrimination: number | null;
  options: ExamQuestionOptionStat[];
}

export interface ExamRankingRow {
  position: number;
  attempt_id: string;
  attempt_number: number;
  invitee_full_name: string;
  invitee_email: string;
  score: number;
  percentage: number;
  passed: boolean;
  correct: number;
  incorrect: number;
  unanswered: number;
  pending: number;
  duration_seconds: number | null;
  fraud_score: number;
  status: string;
}

export interface ExamIntegrityStat {
  low: number;
  medium: number;
  high: number;
  events_total: number;
  medium_threshold: number;
  high_threshold: number;
}
