import { setTimeout as delay } from "node:timers/promises";
import { ServerResponse, type Server } from "node:http";
import express, { type Request, type RequestHandler } from "express";
import {
  GraphQLError, buildSchema, execute, getOperationAST, parse, validate, type DocumentNode,
} from "graphql";
import { useServer } from "graphql-ws/use/ws";
import { WebSocketServer } from "ws";
import type { Role } from "./policy.js";

export type Principal = { subject: string; name: string; roles: Role[] };
type Authorize = () => Promise<Principal | undefined>;
type Context = { actor: Authorize };
type Message = { id: string; ticket_id: string; author: string; body: string; created_at: string };
type Cursor = { ticketId: string; after: string; limit?: number };
type MessageInput = { ticketId: string; requestId: string; body: string };
type GatewayOptions = { portal: string; api: URL; session: RequestHandler };

const schema = buildSchema(`
  type Message { id: ID!, ticketId: ID!, author: String!, body: String!, createdAt: String! }
  type Query { messages(ticketId: ID!, after: ID! = "0", limit: Int! = 50): [Message!]! }
  type Mutation { sendMessage(ticketId: ID!, requestId: ID!, body: String!): Message! }
  type Subscription { messageAdded(ticketId: ID!, after: ID! = "0"): Message! }
`);

function exposed(row: Message) {
  return { id: row.id, ticketId: row.ticket_id, author: row.author, body: row.body, createdAt: row.created_at };
}

function graphError(message: string, code: string) {
  return new GraphQLError(message, { extensions: { code } });
}

function checkedId(value: string, min: bigint) {
  if (!/^\d{1,19}$/.test(value) || BigInt(value) < min || BigInt(value) > 9223372036854775807n) {
    throw graphError("Invalid ticket ID or cursor.", "BAD_USER_INPUT");
  }
  return value;
}

function bodyOf(input: unknown): { query: string; variables?: Record<string, unknown>; operationName?: string } {
  if (!input || typeof input !== "object" || !("query" in input) || typeof input.query !== "string") {
    throw graphError("A GraphQL query is required.", "BAD_USER_INPUT");
  }
  const { query, variables, operationName } = input as { query: string; variables?: unknown; operationName?: unknown };
  if (variables !== undefined && (variables === null || typeof variables !== "object" || Array.isArray(variables))) {
    throw graphError("Invalid GraphQL variables.", "BAD_USER_INPUT");
  }
  if (operationName !== undefined && typeof operationName !== "string") {
    throw graphError("Invalid operation name.", "BAD_USER_INPUT");
  }
  return { query, variables: variables as Record<string, unknown> | undefined, operationName };
}

function documentFor(query: string): DocumentNode {
  if (query.length > 4096) throw graphError("GraphQL operation is too large.", "BAD_USER_INPUT");
  return parse(query, { maxTokens: 250 });
}

export function mountMessaging(app: express.Express, server: Server, options: GatewayOptions) {
  const { portal, api, session } = options;

  async function endpoint<T>(actor: Authorize, ticket: string, suffix = "", data?: unknown): Promise<T> {
    const principal = await actor();
    if (!principal) throw graphError("Sign in again to use this thread.", "UNAUTHENTICATED");
    const url = new URL("/_gateway/tickets/" + checkedId(ticket, 1n) + "/messages" + suffix, api);
    const response = await fetch(url, {
      method: data === undefined ? "GET" : "POST",
      headers: {
        "X-Portal-Subject": principal.subject, "X-Portal-Name": principal.name,
        "X-Portal-Role": principal.roles.includes("supervisor") ? "supervisor" : "agent",
        "Content-Type": "application/json",
      },
      body: data === undefined ? undefined : JSON.stringify(data),
      redirect: "error", signal: AbortSignal.timeout(5000),
    });
    if (response.status === 403 || response.status === 404) {
      throw graphError("You do not have access to this ticket thread.", "FORBIDDEN");
    }
    if (response.status === 409) throw graphError("This request ID already belongs to another message.", "CONFLICT");
    if (response.status === 400) throw graphError("The message or cursor is invalid.", "BAD_USER_INPUT");
    if (!response.ok) throw graphError("The message service is temporarily unavailable.", "UNAVAILABLE");
    return await response.json() as T;
  }

  async function read(args: Cursor, actor: Authorize) {
    const after = checkedId(args.after, 0n);
    const limit = args.limit ?? 50;
    if (limit < 1 || limit > 100) throw graphError("Invalid message page size.", "BAD_USER_INPUT");
    const url = "?" + new URLSearchParams({ after, limit: String(limit) }).toString();
    return (await endpoint<Message[]>(actor, args.ticketId, url)).map(exposed);
  }

  async function* events(args: Cursor, actor: Authorize, signal: AbortSignal) {
    let after = checkedId(args.after, 0n);
    try {
      while (!signal.aborted) {
        const history = await read({ ...args, after }, actor);
        for (const item of history) {
          if (signal.aborted) return;
          after = item.id;
          yield { messageAdded: item };
        }
        if (history.length < 50) await delay(125, undefined, { signal });
      }
    } catch (error) {
      if (!signal.aborted) throw error;
    }
  }

  const root = {
    messages: (args: Cursor, context: Context) => read(args, context.actor),
    sendMessage: async (args: MessageInput, context: Context) => exposed(await endpoint<Message>(
      context.actor, args.ticketId, "", { request_id: args.requestId, body: args.body },
    )),
    messageAdded(args: Cursor, context: Context) {
      const controller = new AbortController();
      const source = events(args, context.actor, controller.signal);
      return {
        [Symbol.asyncIterator]() { return this; },
        next: () => source.next(),
        return() { controller.abort(); return source.return(undefined); },
      };
    },
  };

  app.post("/graphql", session, express.json({ limit: "16kb" }), async (req, res) => {
    res.set("Cache-Control", "no-store");
    if (!req.session.principal) { res.sendStatus(401); return; }
    if (req.get("Origin") !== portal) { res.sendStatus(403); return; }
    try {
      const { query, variables, operationName } = bodyOf(req.body);
      const document = documentFor(query);
      const errors = validate(schema, document);
      if (errors.length) { res.json({ errors }); return; }
      if (getOperationAST(document, operationName)?.operation === "subscription") {
        res.json({ errors: [graphError("Use WebSockets for subscriptions.", "BAD_USER_INPUT")] });
        return;
      }
      res.json(await execute({
        schema, document, operationName, variableValues: variables, rootValue: root,
        contextValue: { actor: () => Promise.resolve(req.session.principal) } satisfies Context,
      }));
    } catch (error) {
      res.json({ errors: [error instanceof GraphQLError ? error : graphError("GraphQL operation failed.", "UNAVAILABLE")] });
    }
  });

  const ws = new WebSocketServer({ noServer: true, maxPayload: 16384 });
  function liveActor(request: Request): Authorize {
    return () => new Promise((resolve, reject) => {
      request.sessionStore.get(request.sessionID, (error, restored) => {
        if (error) reject(error);
        else if (restored?.cookie.expires && new Date(restored.cookie.expires).getTime() <= Date.now()) resolve(undefined);
        else resolve(restored?.principal);
      });
    });
  }

  useServer({
    schema,
    onConnect: async ctx => !!await liveActor(ctx.extra.request as Request)(),
    async onSubscribe(ctx, _id, payload) {
      try {
        if (ctx.subscriptions && Object.keys(ctx.subscriptions).length > 8) {
          return [graphError("Too many open subscriptions.", "BAD_USER_INPUT")];
        }
        const document = documentFor(payload.query);
        const errors = validate(schema, document);
        if (errors.length) return errors;
        if (getOperationAST(document, payload.operationName)?.operation !== "subscription") {
          return [graphError("Only subscriptions use WebSockets.", "BAD_USER_INPUT")];
        }
        return {
          schema, document, operationName: payload.operationName, variableValues: payload.variables,
          rootValue: root, contextValue: { actor: liveActor(ctx.extra.request as Request) } satisfies Context,
        };
      } catch (error) {
        return [error instanceof GraphQLError ? error : graphError("Invalid subscription.", "BAD_USER_INPUT")];
      }
    },
  }, ws, 10_000);

  server.on("upgrade", (req, socket, head) => {
    if (req.url !== "/graphql" || req.headers.origin !== portal) { socket.destroy(); return; }
    const response = new ServerResponse(req);
    session(req as Request, response as express.Response, error => {
      if (error || !(req as Request).session?.principal) { socket.destroy(); return; }
      ws.handleUpgrade(req, socket, head, client => ws.emit("connection", client, req));
    });
  });
}