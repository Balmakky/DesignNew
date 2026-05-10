export type UUID = string;

export type Citation = {
  type: "regulation" | "design" | "context";
  sourceId?: UUID;
  sourceTitle: string;
  pageNumber?: number;
  sectionNumber?: string;
  chunkId?: UUID;
  snippet: string;
};

export type ComplianceIssueContract = {
  issueId: UUID;
  title: string;
  discipline: string;
  severity: "critical" | "high" | "medium" | "low" | "advisory";
  confidence: number;
  status: "open" | "needs_more_info" | "resolved" | "dismissed";
  sourceCitations: Citation[];
  designEvidence: Citation[];
  gapAnalysis: string;
  recommendation: string;
};

