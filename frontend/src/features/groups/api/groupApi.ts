import { httpClient } from '@/lib/axios';
import type { ApiResponse } from '@/types/common';
import type {
  EligibleCustomerItem,
  Group,
  GroupCreate,
  GroupRoundHistoryItem,
  GroupStatusUpdate,
  GroupSuggestNameResponse,
  GroupUpdate,
  RenewalConfirmResponse,
  RenewalPreviewRequest,
  RenewalPreviewResponse,
} from '../types';

export const groupApi = {
  getGroups: async (params?: {
    status?: string;
    location?: string;
    search?: string;
  }): Promise<Group[]> => {
    const queryParams = new URLSearchParams();
    if (params?.status && params.status !== 'All') {
      queryParams.append('status', params.status);
    }
    if (params?.location && params.location.trim()) {
      queryParams.append('location', params.location.trim());
    }
    if (params?.search && params.search.trim()) {
      queryParams.append('search', params.search.trim());
    }

    const queryStr = queryParams.toString();
    const url = `/groups${queryStr ? `?${queryStr}` : ''}`;
    const { data } = await httpClient.get<ApiResponse<Group[]>>(url);
    return data.data;
  },

  getGroup: async (id: string): Promise<Group> => {
    const { data } = await httpClient.get<ApiResponse<Group>>(`/groups/${id}`);
    return data.data;
  },

  suggestGroupName: async (location: string): Promise<GroupSuggestNameResponse> => {
    const { data } = await httpClient.get<ApiResponse<GroupSuggestNameResponse>>(
      `/groups/suggest-name?location=${encodeURIComponent(location.trim())}`,
    );
    return data.data;
  },

  getLocations: async (): Promise<string[]> => {
    const { data } = await httpClient.get<ApiResponse<string[]>>('/groups/locations');
    return data.data;
  },

  createGroup: async (payload: GroupCreate): Promise<Group> => {
    const { data } = await httpClient.post<ApiResponse<Group>>('/groups', payload);
    return data.data;
  },

  updateGroup: async ({
    id,
    payload,
  }: {
    id: string;
    payload: GroupUpdate;
  }): Promise<Group> => {
    const { data } = await httpClient.put<ApiResponse<Group>>(`/groups/${id}`, payload);
    return data.data;
  },

  updateGroupStatus: async ({
    id,
    payload,
  }: {
    id: string;
    payload: GroupStatusUpdate;
  }): Promise<Group> => {
    const { data } = await httpClient.patch<ApiResponse<Group>>(
      `/groups/${id}/status`,
      payload,
    );
    return data.data;
  },

  getGroupRounds: async (groupId: string): Promise<GroupRoundHistoryItem[]> => {
    const { data } = await httpClient.get<ApiResponse<GroupRoundHistoryItem[]>>(
      `/groups/${groupId}/rounds`,
    );
    return data.data;
  },

  getDefaultRenewalPreview: async (groupId: string): Promise<RenewalPreviewResponse> => {
    const { data } = await httpClient.get<ApiResponse<RenewalPreviewResponse>>(
      `/groups/${groupId}/renewal-preview`,
    );
    return data.data;
  },

  calculateRenewalPreview: async ({
    groupId,
    payload,
  }: {
    groupId: string;
    payload: RenewalPreviewRequest;
  }): Promise<RenewalPreviewResponse> => {
    const { data } = await httpClient.post<ApiResponse<RenewalPreviewResponse>>(
      `/groups/${groupId}/renewal-preview`,
      payload,
    );
    return data.data;
  },

  renewGroup: async ({
    groupId,
    payload,
    idempotencyKey,
  }: {
    groupId: string;
    payload: RenewalPreviewRequest;
    idempotencyKey: string;
  }): Promise<RenewalConfirmResponse> => {
    const { data } = await httpClient.post<ApiResponse<RenewalConfirmResponse>>(
      `/groups/${groupId}/renew`,
      { ...payload, idempotency_key: idempotencyKey },
      { headers: { 'Idempotency-Key': idempotencyKey } },
    );
    return data.data;
  },

  getEligibleCustomers: async (params?: {
    search?: string;
    excludeGroupId?: string;
  }): Promise<EligibleCustomerItem[]> => {
    const qs = new URLSearchParams();
    if (params?.search?.trim()) qs.append('search', params.search.trim());
    if (params?.excludeGroupId) qs.append('exclude_group_id', params.excludeGroupId);
    const q = qs.toString();
    const { data } = await httpClient.get<ApiResponse<EligibleCustomerItem[]>>(
      `/groups/eligible-customers${q ? `?${q}` : ''}`,
    );
    return data.data;
  },
};
