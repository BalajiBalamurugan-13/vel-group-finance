import { useMutation, useQuery, useQueryClient, keepPreviousData } from '@tanstack/react-query';
import { collectionApi } from '../api/collectionApi';
import type { CollectionFiltersState, CollectionUpdate } from '../types';

export const COLLECTIONS_QUERY_KEY = ['collections'];

export function useCollections(filters?: CollectionFiltersState) {
  return useQuery({
    queryKey: [
      ...COLLECTIONS_QUERY_KEY,
      filters?.group_id || 'All',
      filters?.member_id || 'All',
      filters?.collector_id || 'All',
      filters?.payment_date || 'All',
      filters?.from_date || '',
      filters?.to_date || '',
    ],
    queryFn: () =>
      collectionApi.getCollections({
        group_id: filters?.group_id,
        member_id: filters?.member_id,
        collector_id: filters?.collector_id,
        payment_date: filters?.payment_date,
        from_date: filters?.from_date,
        to_date: filters?.to_date,
      }),
    placeholderData: keepPreviousData,
    staleTime: 30_000, // 30 seconds — prevents redundant refetches during modal open/close cycles
  });
}

export function useCollection(id: string) {
  return useQuery({
    queryKey: [...COLLECTIONS_QUERY_KEY, id],
    queryFn: () => collectionApi.getCollection(id),
    enabled: Boolean(id),
    staleTime: 30_000,
  });
}

export function useTodayCollections(targetDate?: string) {
  return useQuery({
    queryKey: [...COLLECTIONS_QUERY_KEY, 'today', targetDate || 'today'],
    queryFn: () => collectionApi.getTodayCollections(targetDate),
    staleTime: 30_000,
  });
}

export function useWeeklyCollectionSummary(groupId?: string, enabled: boolean = true) {
  return useQuery({
    queryKey: [...COLLECTIONS_QUERY_KEY, 'weekly', groupId || 'All'],
    queryFn: () => collectionApi.getWeeklySummary(groupId),
    enabled,
    // staleTime: 0 ensures the weekly summary is always refetched on mount so the
    // dashboard never shows stale data from a previous session / business week.
    staleTime: 0,
  });
}

export function useRecordCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: collectionApi.recordCollection,
    onSuccess: async (_, variables) => {
      // Optimistically update repayment progress in all members queries
      if (variables?.member_id) {
        queryClient.setQueriesData<Array<{ id: string; weeks_paid?: number }> | { id: string; weeks_paid?: number }>(
          { queryKey: ['members'] },
          (oldData) => {
            if (!oldData) return oldData;
            if (Array.isArray(oldData)) {
              return oldData.map((m) => {
                if (m.id === variables.member_id) {
                  return {
                    ...m,
                    weeks_paid: Math.max(m.weeks_paid || 0, variables.week_number),
                  };
                }
                return m;
              });
            }
            if (typeof oldData === 'object' && oldData.id === variables.member_id) {
              return {
                ...oldData,
                weeks_paid: Math.max(oldData.weeks_paid || 0, variables.week_number),
              };
            }
            return oldData;
          },
        );
      }

      // Invalidate active collections, members, groups, and dashboard in background (non-blocking)
      queryClient.invalidateQueries({ queryKey: COLLECTIONS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['members'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useRecordBulkCollections() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: collectionApi.recordBulkCollections,
    onSuccess: (_, variables) => {
      // Optimistically update repayment progress in all members queries immediately
      if (variables && Array.isArray(variables)) {
        const itemMap = new Map(variables.map((it) => [it.member_id, it.week_number]));
        queryClient.setQueriesData<Array<{ id: string; weeks_paid?: number }> | { id: string; weeks_paid?: number }>(
          { queryKey: ['members'] },
          (oldData) => {
            if (!oldData) return oldData;
            if (Array.isArray(oldData)) {
              return oldData.map((m) => {
                if (itemMap.has(m.id)) {
                  const recordedWeek = itemMap.get(m.id)!;
                  return {
                    ...m,
                    weeks_paid: Math.max(m.weeks_paid || 0, recordedWeek),
                  };
                }
                return m;
              });
            }
            if (typeof oldData === 'object' && itemMap.has(oldData.id)) {
              const recordedWeek = itemMap.get(oldData.id)!;
              return {
                ...oldData,
                weeks_paid: Math.max(oldData.weeks_paid || 0, recordedWeek),
              };
            }
            return oldData;
          },
        );
      }

      // Invalidate in background for fast modal completion (<500ms)
      queryClient.invalidateQueries({ queryKey: COLLECTIONS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['members'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useRecordWeekPreview(
  params?: {
    payment_date?: string;
    business_week?: number;
    group_ids?: string[];
  },
  options?: { enabled?: boolean },
) {
  return useQuery({
    queryKey: ['record-week-preview', params?.payment_date, params?.business_week, params?.group_ids],
    queryFn: () => collectionApi.previewRecordWeek(params),
    staleTime: 10 * 1000,
    enabled: options?.enabled ?? true,
  });
}

export function useRecordWholeWeek() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: collectionApi.recordWholeWeek,
    onSuccess: (_result) => {
      // Invalidate all relevant queries so the UI reflects the actual recorded state.
      // We do NOT optimistically mutate weeks_paid here because some members may have been
      // skipped (₹0 override) and incrementing their weeks_paid would be incorrect.
      queryClient.invalidateQueries({ queryKey: COLLECTIONS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['members'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useUpdateCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: CollectionUpdate }) =>
      collectionApi.updateCollection(id, payload),
    onSuccess: (_updated, variables) => {
      queryClient.invalidateQueries({ queryKey: COLLECTIONS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: [...COLLECTIONS_QUERY_KEY, variables.id] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['members'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useDeleteCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (id: string) => collectionApi.deleteCollection(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: COLLECTIONS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['members'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}
