<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import MessageThread from "./MessageThread.vue";

type Status = "open" | "in_progress" | "resolved";
type Ticket = {
  id: number; title: string; status: Status; assignee: string; version: number;
  due_at: string; breached_at: string | null;
};
type Event = Pick<Ticket, "status" | "assignee" | "version" | "breached_at"> &
  { kind: string; occurred_at: string };
type Page = { items: Ticket[]; next_before: number | null };
type Conflict = { error: string; current: Ticket };

const labels: Record<Status, string> = { open: "Open", in_progress: "In progress", resolved: "Resolved" };
const events: Record<string, string> = { created: "Ticket created", updated: "Ticket updated", sla_breached: "SLA breached" };
const rows = ref<Ticket[]>([]);
const selected = ref<Ticket | null>(null);
const history = ref<Event[]>([]);
const filter = ref<Status | "">("");
const next = ref<number | null>(null);
const pageCursor = ref<number | null>(null);
const title = ref("");
const minutes = ref(60);
const assignee = ref("");
const editStatus = ref<Status>("open");
const busy = ref(false);
const loading = ref(true);
const message = ref("");
const error = ref("");
const draftKey = ref<string | null>(null);
const identity = ref<{ name: string; roles: string[] } | null>(null);
const localMode = ref(false);
const canEdit = computed(() => localMode.value || identity.value?.roles.includes("supervisor"));

async function readIdentity() {
  try {
    const response = await fetch("/auth/session", { cache: "no-store" });
    if (response.status === 404) {
      localMode.value = true;
    } else if (response.ok) {
      identity.value = await response.json() as { name: string; roles: string[] };
    }
  } catch {
    error.value = "Could not read your session.";
  }
}

async function signOut() {
  try {
    const response = await fetch("/auth/logout", { method: "POST" });
    if (!response.ok) throw new Error("Sign-out failed.");
    window.location.assign("/auth/signed-out");
  } catch {
    error.value = "Could not sign out of Support Desk.";
  }
}
let selectionId = 0;
let listId = 0;

const sla = computed(() => {
  const item = selected.value;
  if (!item) return "";
  if (item.breached_at) return "Breached";
  if (item.status === "resolved") return "Met";
  return new Date(item.due_at).getTime() <= Date.now() ? "Past due" : "Tracking";
});

function date(value: string) {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function useTicket(item: Ticket) {
  selected.value = item;
  editStatus.value = item.status;
  assignee.value = item.assignee;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error("Could not load support data.");
  return await res.json() as T;
}

async function load(before: number | null = null) {
  const id = ++listId;
  loading.value = true;
  const query = new URLSearchParams();
  if (filter.value) query.set("status", filter.value);
  if (before !== null) query.set("before", String(before));
  try {
    const page = await get<Page>("/api/tickets?" + query.toString());
    if (id !== listId) return;
    rows.value = page.items;
    next.value = page.next_before;
    pageCursor.value = before;
  } catch (err) {
    if (id === listId) error.value = err instanceof Error ? err.message : "Could not load tickets.";
  } finally {
    if (id === listId) loading.value = false;
  }
}

async function open(id: number, preserveMessage = false, current?: Ticket) {
  const requestId = ++selectionId;
  if (!preserveMessage) {
    message.value = "";
    error.value = "";
  }
  history.value = [];
  try {
    const item = current ?? await get<Ticket>("/api/tickets/" + id);
    if (requestId !== selectionId) return;
    useTicket(item);
    const items = await get<Event[]>("/api/tickets/" + id + "/history");
    if (requestId === selectionId) history.value = items;
  } catch (err) {
    if (requestId === selectionId) error.value = err instanceof Error ? err.message : "Could not load ticket.";
  }
}

async function create() {
  error.value = "";
  message.value = "";
  busy.value = true;
  draftKey.value ??= crypto.randomUUID();
  try {
    const result = await fetch("/api/tickets", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": draftKey.value },
      body: JSON.stringify({ title: title.value, sla_seconds: minutes.value * 60 }),
    });
    if (!result.ok) throw new Error("Could not submit the ticket. Check the title and SLA, then retry.");
    const item = await result.json() as Ticket;
    title.value = "";
    draftKey.value = null;
    filter.value = "";
    message.value = result.status === 201 ? "Ticket created." : "Existing ticket recovered.";
    await Promise.all([load(), open(item.id, true, item)]);
  } catch (err) {
    error.value = err instanceof Error ? err.message : "Could not submit ticket.";
  } finally {
    busy.value = false;
  }
}

async function save() {
  const item = selected.value;
  if (!item || busy.value || !canEdit.value) return;
  busy.value = true;
  error.value = "";
  message.value = "";
  try {
    const res = await fetch("/api/tickets/" + item.id, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: item.version, assignee: assignee.value, status: editStatus.value }),
    });
    if (res.status === 409) {
      const conflict = await res.json() as Conflict;
      error.value = conflict.error;
      await Promise.all([load(pageCursor.value), open(item.id, true, conflict.current)]);
    } else {
      if (!res.ok) throw new Error("Could not save changes.");
      message.value = "Changes saved.";
      await Promise.all([load(pageCursor.value), open(item.id, true, await res.json() as Ticket)]);
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : "Could not save changes.";
  } finally {
    busy.value = false;
  }
}

async function refresh() {
  const id = selected.value?.id;
  message.value = "";
  error.value = "";
  await Promise.all([load(pageCursor.value), id === undefined ? Promise.resolve() : open(id, true)]);
}

onMounted(() => Promise.all([load(), readIdentity()]));
</script>

<template>
  <header class="mast">
    <span class="mark" aria-hidden="true">+</span><h1>Support Desk</h1>
    <div v-if="identity" class="identity">
      <span>{{ identity.name }}</span>
      <button type="button" class="subtle" @click="signOut">Sign out</button>
    </div>
  </header>
  <main>
    <div class="alerts">
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="message" role="status">{{ message }}</p>
    </div>
    <section class="panel new" aria-labelledby="new-title">
      <h2 id="new-title">Open a ticket</h2>
      <form @submit.prevent="create">
        <label class="subject">Subject
          <input v-model.trim="title" @input="draftKey = null" required maxlength="160" :disabled="busy"
            placeholder="e.g. Payment report does not match">
        </label>
        <label class="minutes">SLA (minutes)
          <input v-model.number="minutes" @input="draftKey = null" required type="number" min="1" max="1440" :disabled="busy">
        </label>
        <button type="submit" :disabled="busy">Create ticket</button>
      </form>
    </section>
    <div class="workspace">
      <section class="panel" aria-labelledby="queue">
        <div class="panel-head">
          <h2 id="queue">Ticket queue</h2>
          <button class="subtle" type="button" @click="refresh" :disabled="loading || busy">Refresh</button>
        </div>
        <label class="filter">Status
          <select v-model="filter" @change="load()" :disabled="busy">
            <option value="">All statuses</option>
            <option v-for="(label, value) in labels" :key="value" :value="value">{{ label }}</option>
          </select>
        </label>
        <p v-if="loading" role="status">Loading tickets…</p>
        <p v-else-if="!rows.length">No tickets match this filter.</p>
        <ul v-else class="tickets">
          <li v-for="row in rows" :key="row.id">
            <button type="button" :aria-pressed="selected?.id === row.id" @click="open(row.id)" :disabled="busy">
              <span><small>#{{ row.id }} · {{ labels[row.status] }}</small>{{ row.title }}</span>
              <span v-if="row.breached_at" class="badge breach">SLA breach</span>
            </button>
          </li>
        </ul>
        <div class="pager" v-if="pageCursor || next">
          <button type="button" class="subtle" v-if="pageCursor" @click="load()" :disabled="loading || busy">Latest</button>
          <button type="button" class="subtle" v-if="next" @click="load(next)" :disabled="loading || busy">Older tickets</button>
        </div>
      </section>
      <section class="panel detail" aria-labelledby="detail-title">
        <template v-if="selected">
          <div class="panel-head"><small>Ticket #{{ selected.id }} · v{{ selected.version }}</small>
            <span class="badge" :class="{ breach: sla === 'Breached' || sla === 'Past due' }">{{ sla }}</span>
          </div>
          <h2 id="detail-title">{{ selected.title }}</h2>
          <p>Due {{ date(selected.due_at) }}</p>
          <form v-if="canEdit" @submit.prevent="save">
            <label>Assignee <input v-model.trim="assignee" maxlength="80" placeholder="Unassigned" :disabled="busy"></label>
            <label>Status
              <select v-model="editStatus" :disabled="busy">
                <option v-for="(label, value) in labels" :key="value" :value="value"
                  :disabled="selected.status === 'resolved' && value !== 'resolved'">{{ label }}</option>
              </select>
            </label>
            <button type="submit" :disabled="busy">Save changes</button>
          </form>
          <p v-if="identity && !canEdit">A supervisor can assign or update this ticket.</p>
          <MessageThread v-if="identity" :key="selected.id" :ticket-id="selected.id" />
          <h3>Activity</h3>
          <ol class="history">
            <li v-for="event in history" :key="event.version">
              <strong>{{ events[event.kind] }}</strong>
              <small>v{{ event.version }} · {{ date(event.occurred_at) }} · {{ event.assignee || 'Unassigned' }}</small>
            </li>
          </ol>
        </template>
        <template v-else><h2 id="detail-title">Ticket details</h2><p>Select a ticket to see its status and history.</p></template>
      </section>
    </div>
  </main>
</template>