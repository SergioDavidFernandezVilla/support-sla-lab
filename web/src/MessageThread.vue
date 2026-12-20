<script setup lang="ts">
import { createClient, type Client } from "graphql-ws";
import { onMounted, onUnmounted, ref } from "vue";

interface Message { id: string; author: string; body: string; createdAt: string }
type State = "connecting" | "live" | "retrying" | "denied";
const props = defineProps<{ ticketId: number }>();
const state = ref<State>("connecting");
const items = ref<Message[]>([]);
const draft = ref("");
const sending = ref(false);
const feedback = ref("");
const statuses: Record<State, string> = {
  connecting: "Connecting to this thread.",
  live: "Live connection.",
  retrying: "Connection lost. Reconnecting…",
  denied: "You do not have access to this thread.",
};

const fields = "id author body createdAt";
let cursor = "0";
let requestId: string | undefined;
let liveClient: Client | undefined;
let retryTimer: ReturnType<typeof setTimeout> | undefined;
let attempts = 0;
let stopped = false;

function accept(message: Message) {
  if (BigInt(message.id) <= BigInt(cursor)) return;
  cursor = message.id;
  items.value = [...items.value.slice(-99), message];
}

function retry() {
  if (stopped || state.value === "denied" || retryTimer !== undefined) return;
  state.value = "retrying";
  const timeout = Math.min(5000, 400 * 2 ** attempts++);
  retryTimer = setTimeout(() => {
    retryTimer = undefined;
    connect();
  }, timeout);
}

function connect() {
  if (stopped) return;
  const url = new URL("/graphql", window.location.href);
  url.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const client = createClient({
    url: url.href,
    retryAttempts: 0,
    connectionAckWaitTimeout: 5000,
    on: {
      connected: () => {
        if (client === liveClient && !stopped) {
          state.value = "live";
          attempts = 0;
        }
      },
    },
  });
  liveClient = client;
  client.subscribe<{ messageAdded: Message }>({
    query: "subscription ($ticket: ID!, $after: ID!) { messageAdded(ticketId: $ticket, after: $after) { " + fields + " } }",
    variables: { ticket: String(props.ticketId), after: cursor },
  }, {
    next(result) {
      if (result.errors?.length) {
        errorResult(result.errors);
        return;
      }
      if (result.data?.messageAdded) accept(result.data.messageAdded);
    },
    error(error) { errorResult(error); },
    complete() { if (client === liveClient) retry(); },
  });

  function errorResult(error: unknown) {
    if (client !== liveClient || stopped) return;
    if (Array.isArray(error) && error.some(item => {
      const payload = item as { extensions?: { code?: unknown } };
      return ["FORBIDDEN", "UNAUTHENTICATED"].includes(String(payload.extensions?.code));
    })) {
      state.value = "denied";
    } else {
      retry();
    }
    void client.dispose();
  }
}

async function send() {
  const body = draft.value.trim();
  if (sending.value || state.value !== "live" || !body) return;
  requestId ??= crypto.randomUUID();
  sending.value = true;
  feedback.value = "";
  try {
    const response = await fetch("/graphql", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: "mutation ($ticket: ID!, $request: ID!, $body: String!) { sendMessage(ticketId: $ticket, requestId: $request, body: $body) { id } }",
        variables: { ticket: String(props.ticketId), request: requestId, body },
      }),
    });
    if (!response.ok) {
      if (response.status === 401 || response.status === 403) state.value = "denied";
      throw new Error("Could not send the message.");
    }
    const payload = await response.json() as { data?: { sendMessage?: { id: string } }; errors?: { message: string; extensions?: { code?: string } }[] };
    if (!payload.data?.sendMessage) {
      if (payload.errors?.some(error => ["FORBIDDEN", "UNAUTHENTICATED"].includes(error.extensions?.code ?? ""))) {
        state.value = "denied";
      }
      throw new Error(payload.errors?.[0]?.message ?? "Could not send the message.");
    }
    draft.value = "";
    requestId = undefined;
  } catch (error) {
    feedback.value = (error instanceof Error ? error.message : "Could not send the message.") + " Your draft is saved here.";
  } finally {
    sending.value = false;
  }
}

onMounted(connect);
onUnmounted(() => {
  stopped = true;
  clearTimeout(retryTimer);
  void liveClient?.dispose();
});
</script>

<template>
  <section class="thread" aria-labelledby="thread-title">
    <h3 id="thread-title">Private messages</h3>
    <p role="status" class="thread-status">{{ statuses[state] }}</p>
    <div role="log" aria-label="Ticket messages" aria-relevant="additions" class="thread-log" tabindex="0">
      <p v-if="items.length === 0 && state === 'live'">No messages yet.</p>
      <ol v-if="state !== 'denied'">
        <li v-for="item in items" :key="item.id" :data-message-id="item.id">
          <div><strong>{{ item.author }}</strong> <time :datetime="item.createdAt">{{ new Date(item.createdAt).toLocaleString() }}</time></div>
          <p>{{ item.body }}</p>
        </li>
      </ol>
    </div>
    <form v-if="state !== 'denied'" class="thread-compose" @submit.prevent="send">
      <label for="message-body">Message</label>
      <textarea id="message-body" v-model="draft" maxlength="2000" rows="3" required
        :readonly="sending" @input="requestId = undefined" />
      <button type="submit" :aria-disabled="sending || state !== 'live'">Send message</button>
    </form>
    <p v-if="feedback" role="alert">{{ feedback }}</p>
  </section>
</template>