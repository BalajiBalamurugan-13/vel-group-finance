import { useMutation, useQuery, useQueryClient, keepPreviousData } from '@tanstack/react-query';
import { groupApi } from '../api/groupApi';
import type { GroupFiltersState } from '../types';

export const GROUPS_QUERY_KEY = ['groups'];

export function useGroups(
  filters?: GroupFiltersState,
  options?: { enabled?: boolean },
) {
  return useQuery({
    queryKey: [
      ...GROUPS_QUERY_KEY,
      filters?.status || 'All',
      filters?.location || '',
      filters?.search || '',
    ],
    queryFn: () =>
      groupApi.getGroups({
        status: filters?.status,
        location: filters?.location,
        search: filters?.search,
      }),
    placeholderData: keepPreviousData,
    staleTime: 60_000, // 60 seconds — groups are cached across page switches
    enabled: options?.enabled ?? true,
  });
}

export function useGroup(id: string) {
  return useQuery({
    queryKey: [...GROUPS_QUERY_KEY, id],
    queryFn: () => groupApi.getGroup(id),
    enabled: Boolean(id),
  });
}

export function useSuggestGroupName(location: string, enabled = true) {
  return useQuery({
    queryKey: ['group-suggest-name', location.trim()],
    queryFn: () => groupApi.suggestGroupName(location),
    enabled: enabled && Boolean(location.trim()),
    staleTime: 5000,
  });
}

export function useLocations(enabled = true) {
  return useQuery({
    queryKey: ['group-locations'],
    queryFn: () => groupApi.getLocations(),
    staleTime: 60_000,
    enabled,
  });
}

export function useCreateGroup() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: groupApi.createGroup,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: GROUPS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: ['group-locations'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useUpdateGroup() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: groupApi.updateGroup,
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({ queryKey: GROUPS_QUERY_KEY });
      queryClient.invalidateQueries({
        queryKey: [...GROUPS_QUERY_KEY, variables.id],
      });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useUpdateGroupStatus() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: groupApi.updateGroupStatus,
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({ queryKey: GROUPS_QUERY_KEY });
      queryClient.invalidateQueries({
        queryKey: [...GROUPS_QUERY_KEY, variables.id],
      });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
    },
  });
}

export function useGroupRounds(groupId: string, enabled = true) {
  return useQuery({
    queryKey: [...GROUPS_QUERY_KEY, groupId, 'rounds'],
    queryFn: () => groupApi.getGroupRounds(groupId),
    enabled: Boolean(groupId) && enabled,
  });
}

export function useDefaultRenewalPreview(groupId: string, enabled = true) {
  return useQuery({
    queryKey: [...GROUPS_QUERY_KEY, groupId, 'renewal-preview'],
    queryFn: () => groupApi.getDefaultRenewalPreview(groupId),
    enabled: Boolean(groupId) && enabled,
    staleTime: 0,
  });
}

export function useEligibleCustomers(search: string, excludeGroupId?: string, enabled = true) {
  return useQuery({
    queryKey: ['eligible-customers', search.trim(), excludeGroupId || ''],
    queryFn: () => groupApi.getEligibleCustomers({ search, excludeGroupId }),
    enabled,
    staleTime: 10_000,
  });
}

export function useRenewGroup() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: groupApi.renewGroup,
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({ queryKey: GROUPS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: [...GROUPS_QUERY_KEY, variables.groupId] });
      queryClient.invalidateQueries({ queryKey: [...GROUPS_QUERY_KEY, variables.groupId, 'rounds'] });
      queryClient.invalidateQueries({ queryKey: ['members'] });
      queryClient.invalidateQueries({ queryKey: ['collections'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['record-week-preview'] });
      queryClient.invalidateQueries({ queryKey: ['loan-risk'] });
      queryClient.invalidateQueries({ queryKey: ['profit'] });
      queryClient.invalidateQueries({ queryKey: ['investments'] });
    },
  });
}
