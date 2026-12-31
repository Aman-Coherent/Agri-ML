import { create } from "zustand";

export interface JobProgress {
  done: number;
  failed: number;
  needs_source: number;
  total: number;
}

interface JobState {
  progress: Record<string, JobProgress>; // jobId -> live numbers
  setProgress: (jobId: string, progress: JobProgress) => void;
}

/**
 * Only the fast-moving numbers of a running job. Its status, message and
 * everything else come from the server (the ["jobs"] query), so the screen
 * can never disagree with what is stored.
 */
export const useJobStore = create<JobState>((set) => ({
  progress: {},
  setProgress: (jobId, progress) => set((state) => ({ progress: { ...state.progress, [jobId]: progress } })),
}));
