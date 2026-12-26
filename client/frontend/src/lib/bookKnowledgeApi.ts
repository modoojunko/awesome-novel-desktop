import { api } from "./api";

export interface BookItemChapter {
  chapter_id: string;
  chapter_ref: string;
  chapter_no: number;
  chapter_title: string;
}

export interface BookItemChange extends BookItemChapter {
  id: string;
  volume_id: string;
  volume_no: number;
  volume_title: string;
  change_type: string;
  change_type_label: string;
  holder_name: string;
  detail: string;
  evidence: string;
  sort_order: number;
  is_current: boolean;
}

export interface BookKnowledgeItem {
  name: string;
  summary: string;
  holder: string;
  status: string;
  first_chapter: BookItemChapter;
  changes: BookItemChange[];
}

export interface ManualItemEntry {
  key: string;
  value: string;
}

export interface BookKnowledgeItemsData {
  count: number;
  items: BookKnowledgeItem[];
  manual_entries: ManualItemEntry[];
}

export interface BookKnowledgeTimelineEvent {
  id: string;
  chapter_id: string;
  chapter_ref: string;
  chapter_no: number;
  chapter_title: string;
  volume_id: string;
  volume_no: number;
  volume_title: string;
  kind: string;
  kind_label: string;
  title: string;
  detail: string;
  source: string;
  evidence: string;
  sort_order: number;
  kind_order: number;
}

export interface BookKnowledgeTimelineData {
  count: number;
  events: BookKnowledgeTimelineEvent[];
}

export const bookKnowledgeApi = {
  items: (novelId: string) =>
    api.get(`/novels/${encodeURIComponent(novelId)}/book-knowledge/items`) as Promise<BookKnowledgeItemsData>,
  timeline: (novelId: string) =>
    api.get(`/novels/${encodeURIComponent(novelId)}/book-knowledge/timeline`) as Promise<BookKnowledgeTimelineData>,
};
