export type ID = string;

export type Role = "owner" | "admin" | "manager" | "member" | "viewer";

export type DocumentStatus = "processing" | "ready" | "failed" | "archived";

export type Classification = "public" | "internal" | "confidential" | "restricted";

export type FileType = "pdf" | "docx" | "txt" | "csv" | "xlsx" | "pptx" | "md";

export type UserStatus = "active" | "invited" | "disabled";

export type AuditStatus = "success" | "failure";

export type AuditAction =
  | "LOGIN"
  | "LOGOUT"
  | "DOCUMENT_UPLOAD"
  | "DOCUMENT_VIEW"
  | "DOCUMENT_UPDATE"
  | "DOCUMENT_INDEXED"
  | "DOCUMENT_DOWNLOAD"
  | "DOCUMENT_DELETE"
  | "INGESTION_FAILED"
  | "QUERY"
  | "USER_INVITED"
  | "USER_ACTIVATED"
  | "USER_REMOVED"
  | "PERMISSION_CHANGED"
  | "DOCUMENT_ACCESS_REVOKED"
  | "DOCUMENT_ACCESS_GRANTED"
  | "REVOCATION_EVENT_PROCESSED"
  | "REVOCATION_SYNC_FAILED"
  | "EVIDENCE_REVALIDATED"
  | "KBPDE_INTEGRITY_CHECKED"
  | "KBPDE_DUPLICATE_DETECTED"
  | "KBPDE_CONFLICT_DETECTED"
  | "KBPDE_ANOMALY_DETECTED"
  | "KBPDE_QUARANTINED"
  | "KBPDE_ADMIN_DECISION"
  | "KBPDE_RESCAN"
  | "KBPDE_ANALYSIS_FAILED"
  | "KBPDE_RETRIEVAL_EXCLUDED"
  | "CLEVE_ANSWER_VALIDATED"
  | "CLEVE_MESSAGE_VERIFIED"
  | "DDVE_DELETION_VERIFIED"
  | "DDVE_DELETION_PARTIAL"
  | "DDVE_DELETION_FAILED"
  | "CTILD_ISOLATION_EVENT"
  | "CTILD_ENUMERATION_ALERT"
  | "API_KEY_CREATED"
  | "API_KEY_ROTATED"
  | "API_KEY_REVOKED"
  | "COLLECTION_CREATE"
  | "COLLECTION_UPDATE"
  | "COLLECTION_DELETE"
  | "SETTINGS_UPDATED"
  | "PASSWORD_CHANGED"
  | "TENANT_RENAMED";

export type TimeRange = "7d" | "30d" | "90d";

export interface Organization {
  id: ID;
  name: string;
  plan: "Enterprise" | "Business" | "Free";
  memberCount: number;
  role: Role;
  createdAt: string;
}

export interface CurrentUser {
  id: ID;
  name: string;
  email: string;
  role: Role;
  department: string;
  avatarUrl?: string;
}

export interface User {
  id: ID;
  name: string;
  email: string;
  role: Role;
  department: string;
  status: UserStatus;
  lastActive: string;
  createdAt: string;
}

export interface Collection {
  id: ID;
  name: string;
  description: string;
  documentCount: number;
  readyCount?: number;
  processingCount?: number;
  failedCount?: number;
  storageBytes?: number;
  owner: string;
  updatedAt: string;
  visibility: "everyone" | "members" | "restricted";
  color: string;
}

export interface DocumentRecord {
  id: ID;
  name: string;
  fileType: FileType;
  sizeBytes: number;
  collectionId: ID;
  collectionName: string;
  owner: string;
  department: string;
  classification: Classification;
  status: DocumentStatus;
  createdAt: string;
  updatedAt: string;
  pageCount: number;
  chunkCount: number;
  tags: string[];
  versionNumber?: number;
  trustScore?: number;
  riskScore?: number;
  securityStatus?: string;
  contentSha256?: string | null;
}

export interface DocumentPage {
  pageNumber: number;
  title: string;
  paragraphs: { id: string; text: string; highlight?: string }[];
}

export interface Citation {
  index: number;
  documentId: ID;
  documentName: string;
  collectionName: string;
  pageNumber: number;
  quote: string;
}

export type MessageRole = "user" | "assistant";

export type PermissionLevel = "READ" | "WRITE" | "ADMIN";
export type PermissionStatus = "ACTIVE" | "REVOKED";
export type RevocationEventStatus = "PENDING" | "PROCESSING" | "COMPLETED" | "FAILED";
export type ClaimVerificationStatus =
  | "VERIFIED"
  | "REVALIDATION_REQUIRED"
  | "UNSUPPORTED"
  | "REVOKED_EVIDENCE";

export interface DocumentAccessEntry {
  id: ID;
  userId?: ID | null;
  userName?: string | null;
  userEmail?: string | null;
  role?: string | null;
  permissionLevel: PermissionLevel;
  status: PermissionStatus;
  grantedAt: string;
  revokedAt?: string | null;
  revokedBy?: ID | null;
  revokedByName?: string | null;
  revocationReason?: string | null;
  latestSyncStatus?: RevocationEventStatus | null;
}

export interface RevocationEventRecord {
  id: ID;
  tenantId: ID;
  documentId: ID;
  affectedUserId: ID;
  actorUserId?: ID | null;
  eventType: string;
  status: RevocationEventStatus;
  attempts: number;
  maxAttempts: number;
  lastError?: string | null;
  createdAt: string;
  processedAt?: string | null;
  payload: Record<string, unknown>;
}

export interface DocumentRevocationsResponse {
  documentId: ID;
  entries: DocumentAccessEntry[];
  events: RevocationEventRecord[];
}

export interface EvidenceLineageItem {
  id: ID;
  messageId: ID;
  documentId?: ID | null;
  sourceDocumentId: string;
  documentName?: string | null;
  chunkId: string;
  chunkIndex: number;
  pageNumber: number;
  citationIndex?: number | null;
  relevanceScore: number;
  evidenceStatus: "ACTIVE" | "REVOKED" | "DELETED";
  documentVersion?: number;
  evidenceTrustStatus?: string;
  authorizedForViewer: boolean;
  createdAt: string;
}

export type CleveStatus =
  | "SUPPORTED"
  | "CONTRADICTED"
  | "PARTIALLY_SUPPORTED"
  | "INSUFFICIENT_EVIDENCE"
  | "CONFLICTING_EVIDENCE"
  | "NOT_VERIFIABLE";

export interface AnswerClaimItem {
  id: ID;
  claimIndex: number;
  claimText: string;
  verificationStatus: ClaimVerificationStatus;
  cleveStatus?: CleveStatus;
  verificationScore?: number;
  verificationExplanation?: string | null;
  evidenceTrustStatus?: string;
  regenerationAttempts?: number;
  validatedText?: string | null;
  revalidatedText?: string | null;
  lastRevalidatedAt?: string | null;
  supportingDocumentIds: string[];
  supportingChunkIds: string[];
}

export interface MessageLineageResponse {
  messageId: ID;
  conversationId: ID;
  revalidationRequired: boolean;
  revokedDocumentIds: string[];
  lineage: EvidenceLineageItem[];
  claims: AnswerClaimItem[];
}

export interface MessageRevalidationResponse {
  messageId: ID;
  conversationId: ID;
  content: string;
  citations: Citation[];
  revalidationRequired: boolean;
  affectedClaimsCount: number;
  revalidatedClaimsCount: number;
  unsupportedClaimsCount: number;
  claims: AnswerClaimItem[];
  lineage: EvidenceLineageItem[];
}

export interface ChatMessage {
  id: ID;
  role: MessageRole;
  content: string;
  citations?: Citation[];
  createdAt: string;
  model?: string;
  latencyMs?: number;
  tokenCount?: number;
  feedback?: "up" | "down" | null;
  provisional?: boolean;
  verified?: boolean;
  cached?: boolean;
  cancelled?: boolean;
  error?: string;
  errorCode?: string;
  errorRetryable?: boolean;
  revalidationRequired?: boolean;
  hasConflictingEvidence?: boolean;
  revokedCitationCount?: number;
  claims?: AnswerClaimItem[];
}

export type KbRiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type KbSecurityStatus =
  | "VERIFIED"
  | "MONITORED"
  | "RESTRICTED"
  | "QUARANTINED"
  | "APPROVED"
  | "REJECTED"
  | "FALSE_POSITIVE"
  | "ANALYSIS_FAILED";
export type KbIntegrityStatus =
  | "VERIFIED"
  | "EXACT_DUPLICATE"
  | "MODIFIED_VERSION"
  | "METADATA_ANOMALY"
  | "HASH_MISMATCH";
export type ConflictReviewStatus =
  | "OPEN"
  | "RESOLVED"
  | "DISMISSED_HISTORICAL"
  | "SUPERSEDED";
export type AdminReviewAction =
  | "approve"
  | "quarantine"
  | "reject"
  | "false_positive";

export interface DocumentProvenanceRecord {
  id: ID;
  documentId: ID;
  fileHash: string;
  versionNumber: number;
  uploaderId?: ID | null;
  uploaderName?: string | null;
  uploadTimestamp: string;
  fileName: string;
  fileSize: number;
  sourceMetadata: Record<string, unknown>;
  integrityStatus: KbIntegrityStatus;
  duplicateOfDocumentId?: ID | null;
  hashChangedFromPrevious: boolean;
}

export interface PoisoningSignalRecord {
  id: ID;
  documentId: ID;
  assessmentId: ID;
  chunkId?: string | null;
  signalType: string;
  severity: KbRiskLevel;
  scoreContribution: number;
  title: string;
  description: string;
  relatedDocumentId?: ID | null;
  relatedDocumentName?: string | null;
  evidence: Record<string, unknown>;
  status: string;
  createdAt: string;
}

export interface KnowledgeConflictRecord {
  id: ID;
  topicKey: string;
  claimTopic: string;
  docAId?: ID | null;
  docAName?: string | null;
  docBId?: ID | null;
  docBName?: string | null;
  chunkAId?: string | null;
  chunkBId?: string | null;
  statementA: string;
  statementB: string;
  valueA?: string | null;
  valueB?: string | null;
  contextMetadata: Record<string, unknown>;
  isLegitimateScopedDifference: boolean;
  severity: KbRiskLevel;
  reviewStatus: ConflictReviewStatus;
  resolutionNote?: string | null;
  resolvedBy?: ID | null;
  resolvedAt?: string | null;
  createdAt: string;
}

export interface SecurityAssessmentSummary {
  id: ID;
  documentId: ID;
  documentName: string;
  uploaderName: string;
  uploadedAt: string;
  versionNumber: number;
  fileHash?: string | null;
  integrityStatus: string;
  trustScore: number;
  riskScore: number;
  riskLevel: KbRiskLevel;
  verificationStatus: KbSecurityStatus;
  policyAction: string;
  explanation: string;
  signalCount: number;
  flaggedChunkCount: number;
  conflictCount: number;
  analysisStatus: string;
  analysisError?: string | null;
  reviewedByName?: string | null;
  reviewedAt?: string | null;
  reviewNote?: string | null;
}

export interface DocumentSecurityDetail {
  assessment: SecurityAssessmentSummary;
  provenanceHistory: DocumentProvenanceRecord[];
  signals: PoisoningSignalRecord[];
  conflicts: KnowledgeConflictRecord[];
  chunkRisks: { chunk_id: string; risk_score: number; reasons: string[] }[];
}

export interface KbSecurityOverview {
  totalDocumentsAnalyzed: number;
  verifiedDocuments: number;
  suspiciousDocuments: number;
  quarantinedDocuments: number;
  duplicateDocuments: number;
  conflictingClaims: number;
  highRiskChunks: number;
  pendingReviews: number;
  assessments: SecurityAssessmentSummary[];
  recentAlerts: PoisoningSignalRecord[];
  openConflicts: KnowledgeConflictRecord[];
}

export interface Conversation {
  id: ID;
  title: string;
  collectionId: ID | null;
  updatedAt: string;
  messageCount: number;
  messages: ChatMessage[];
}

export interface AuditEvent {
  id: ID;
  timestamp: string;
  user: string;
  userEmail: string;
  action: AuditAction;
  resource: string;
  resourceType: string;
  ipAddress: string;
  status: AuditStatus;
  userAgent: string;
  metadata: Record<string, string>;
}

export interface ApiKey {
  id: ID;
  name: string;
  environment: "live" | "test";
  maskedKey: string;
  createdAt: string;
  lastUsedAt: string | null;
  expiresAt: string | null;
  permissions: string[];
}

export interface MetricPoint {
  date: string;
  queries: number;
  successful: number;
  failed: number;
  tokens: number;
  latencyMs: number;
  storageGb: number;
}

export interface UsageMetrics {
  totalQueries: number;
  tokensConsumed: number;
  averageLatencyMs: number;
  documentsProcessed: number;
  storageUsedGb: number;
  storageQuotaGb: number;
  apiRequests: number;
  series: MetricPoint[];
  modelUsage: { model: string; requests: number; share: number }[];
}

export interface DashboardStats {
  documents: { value: number; delta: number; label: string };
  processedDocuments?: { value: number; delta: number; label: string };
  failedDocuments?: { value: number; delta: number; label: string };
  collections?: { value: number; delta: number; label: string };
  users: { value: number; delta: number; label: string };
  queries: { value: number; delta: number; label: string };
  storage: { value: number; quota: number; label: string };
}

export interface NotificationItem {
  id: ID;
  title: string;
  detail: string;
  kind: "document" | "user" | "api_key" | "security" | "system";
  status: "success" | "failure";
  timestamp: string;
  href: string;
}

export interface RetrievalPerformance {
  avgResponseMs: number;
  retrievalAccuracy: number;
  citationCoverage: number;
  failedQueries: number;
}

export interface ActivityEvent {
  id: ID;
  actor: string;
  action: string;
  target: string;
  timestamp: string;
  type: "upload" | "invite" | "api_key" | "update" | "query" | "permission";
}

export interface SecurityStatusItem {
  label: string;
  status: "active" | "attention" | "inactive";
  detail: string;
}

export type PermissionKey =
  | "view_documents"
  | "upload_documents"
  | "delete_documents"
  | "manage_users"
  | "manage_roles"
  | "view_audit_logs"
  | "manage_api_keys"
  | "manage_ai_settings";

export type PermissionMatrix = Record<PermissionKey, Record<Role, boolean>>;

export interface SettingsGeneral {
  organizationName: string;
  description: string;
  defaultCollectionId: ID | null;
  supportEmail: string;
}

export interface SettingsSecurity {
  mfaRequired: boolean;
  sessionTimeoutMinutes: number;
  minPasswordLength: number;
  requireUppercase: boolean;
  requireNumber: boolean;
  ssoEnabled: boolean;
  ssoProvider: string;
  ipAllowlistEnabled: boolean;
  ipAllowlist: string[];
}

export interface SettingsAI {
  defaultModel: string;
  temperature: number;
  maxResponseTokens: number;
  retrievalTopK: number;
  rerankingEnabled: boolean;
  requireCitations: boolean;
}

export interface SettingsNotifications {
  securityAlerts: boolean;
  memberJoinedAlerts: boolean;
  documentProcessingAlerts: boolean;
  usageThresholdAlerts: boolean;
  weeklyDigest: boolean;
  productUpdates: boolean;
}

export interface SettingsBilling {
  planName: string;
  planPrice: string;
  seatsUsed: number;
  seatsTotal: number;
  storageUsedGb: number;
  storageTotalGb: number;
  renewsAt: string;
  billingEmail: string;
  autoRenew: boolean;
  invoiceDelivery: "email" | "portal";
  purchaseOrderNumber: string;
}

export interface Invoice {
  id: ID;
  number: string;
  issuedAt: string;
  amount: string;
  status: "paid" | "open" | "refunded";
}

export interface SearchResult {
  id: ID;
  title: string;
  subtitle: string;
  type: "document" | "user" | "collection" | "setting" | "page";
  href: string;
}

export interface CleveClaimVerification {
  id: ID;
  messageId: ID;
  claimIndex: number;
  claimText: string;
  cleveStatus: CleveStatus;
  verificationStatus: ClaimVerificationStatus;
  verificationScore: number;
  verificationExplanation?: string | null;
  evidenceTrustStatus: string;
  regenerationAttempts: number;
  validatedText?: string | null;
  supportingDocumentIds: string[];
  supportingChunkIds: string[];
  createdAt: string;
}

export interface CleveMessageVerifyResponse {
  messageId: ID;
  conversationId: ID;
  content: string;
  citations: Citation[];
  overallStatus: CleveStatus;
  regenerationAttempts: number;
  revalidationRequired: boolean;
  hasConflictingEvidence: boolean;
  supportedCount: number;
  flaggedCount: number;
  claims: AnswerClaimItem[];
}

export interface CleveOverview {
  totalClaims: number;
  supportedClaims: number;
  partiallySupportedClaims: number;
  insufficientClaims: number;
  contradictedClaims: number;
  conflictingClaims: number;
  notVerifiableClaims: number;
  recentClaims: CleveClaimVerification[];
}

export type DeletionStatus =
  | "REQUESTED"
  | "IN_PROGRESS"
  | "PARTIALLY_COMPLETED"
  | "VERIFICATION_PENDING"
  | "VERIFIED_DELETED"
  | "FAILED";

export interface DeletionJobRecord {
  id: ID;
  tenantId: ID;
  documentId?: ID | null;
  sourceDocumentId: string;
  documentName: string;
  requestedByUserId?: ID | null;
  requestedByName?: string | null;
  status: DeletionStatus;
  attempts: number;
  maxAttempts: number;
  nextRetryAt?: string | null;
  requestedAt: string;
  completedAt?: string | null;
  verifiedAt?: string | null;
  targetSummary: Record<string, unknown>;
  componentStates: Record<string, Record<string, unknown>>;
  verificationReport: Record<string, unknown>;
  reportSha256?: string | null;
  checksumValid?: boolean | null;
  lastError?: string | null;
}

export interface DeletionOverview {
  totalJobs: number;
  verifiedDeleted: number;
  pendingOrInProgress: number;
  partiallyCompleted: number;
  failed: number;
  jobs: DeletionJobRecord[];
}

export interface IsolationEventRecord {
  id: ID;
  tenantId?: ID | null;
  targetTenantId?: ID | null;
  userId?: ID | null;
  userEmail?: string | null;
  eventType: string;
  severity: KbRiskLevel;
  resourceType?: string | null;
  resourceId?: string | null;
  endpoint?: string | null;
  ipAddress?: string | null;
  blocked: boolean;
  alertTriggered: boolean;
  details: Record<string, unknown>;
  createdAt: string;
}

export interface IsolationOverview {
  scopeApplied: "tenant" | "global";
  isPlatformAdmin: boolean;
  totalEvents: number;
  blockedCount: number;
  alertCount: number;
  highOrCriticalCount: number;
  eventsLast24h: number;
  activeAlerts: IsolationEventRecord[];
  events: IsolationEventRecord[];
}

export interface IsolationSelfCheckResult {
  status: "PASS" | "FAIL";
  checksRun: number;
  checksPassed: number;
  verifiedBoundaries: string[];
  testedAt: string;
  details: Record<string, boolean>;
}
