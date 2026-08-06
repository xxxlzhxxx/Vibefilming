import path from "node:path";
import readline from "node:readline";
import { spawnSync } from "node:child_process";
import { Codex } from "@openai/codex-sdk";

const root = process.env.VIBEFILMING_ROOT || process.cwd();
const python = process.env.VIBEFILMING_PYTHON || "python3";
const apiKey = process.env.VIBEFILMING_CODEX_API_KEY;
const baseUrl = process.env.VIBEFILMING_CODEX_BASE_URL;
const model = process.env.VIBEFILMING_CODEX_MODEL;
const reasoningEffort = process.env.VIBEFILMING_CODEX_REASONING_EFFORT || "medium";
const sandboxMode = process.env.VIBEFILMING_CODEX_SANDBOX_MODE || "workspace-write";
const executor = path.join(root, "codex_film_tool_executor.py");

if (!apiKey) {
  throw new Error("VIBEFILMING_CODEX_API_KEY is required");
}
if (!model) {
  throw new Error("VIBEFILMING_CODEX_MODEL is required");
}

function runExecutor(args, input = null, timeout = 30_000) {
  const result = spawnSync(python, [executor, ...args], {
    cwd: root,
    input: input === null ? undefined : JSON.stringify(input),
    encoding: "utf8",
    timeout,
    maxBuffer: 32 * 1024 * 1024,
    env: process.env,
  });
  if (result.error) {
    throw result.error;
  }
  const stdout = (result.stdout || "").trim();
  if (!stdout) {
    throw new Error(`film tool executor returned no JSON: ${result.stderr || "unknown error"}`);
  }
  const payload = JSON.parse(stdout);
  if (result.status !== 0 || payload.ok === false) {
    throw new Error(payload.error || payload.data?.msg || result.stderr || "film tool failed");
  }
  return payload;
}

const filmTools = runExecutor(["--list"]).tools;
const filmToolNames = filmTools.map((tool) => tool.name);
const actionSchema = {
  type: "object",
  properties: {
    kind: { type: "string", enum: ["film_tool", "final"] },
    summary: { type: "string" },
    tool: { type: "string", enum: ["", ...filmToolNames] },
    arguments_json: { type: "string" },
    response: { type: "string" },
  },
  required: ["kind", "summary", "tool", "arguments_json", "response"],
  additionalProperties: false,
};

const codex = new Codex({ apiKey, baseUrl });
let thread = null;
let initialized = false;
let activeProjectId = process.env.VIBEFILMING_ACTIVE_PROJECT || "";

function emit(requestId, event) {
  process.stdout.write(`${JSON.stringify({ request_id: requestId, event })}\n`);
}

function toolCatalog() {
  return JSON.stringify(
    filmTools.map((tool) => ({
      name: tool.name,
      description: tool.description,
      inputSchema: tool.inputSchema,
    })),
  );
}

function buildFirstPrompt(request) {
  return [
    "You are the VibeFilming director agent runtime.",
    "You may use Codex built-in repository tools for reading skills and writing textual project artifacts.",
    "Never read or print credential files, API keys, auth tokens, .env files, or vibefilming.config.json.",
    "Never invoke codex_film_tool_executor.py directly and never call media APIs from shell commands.",
    "When the next operation is a film/media operation, return kind=film_tool with one tool and JSON-string arguments.",
    "When the user request is complete, return kind=final and put the user-facing answer in response.",
    "For kind=film_tool, response must be empty. For kind=final, tool must be empty and arguments_json must be '{}'.",
    "Perform at most one film tool call per structured action. The bridge will execute it and return the result.",
    "Treat manifest.json as phase state and director_plan.json as the production source of truth.",
    "",
    "<film_tools>",
    toolCatalog(),
    "</film_tools>",
    "",
    "<vibefilming_domain_instructions>",
    request.system_prompt || "",
    "</vibefilming_domain_instructions>",
    "",
    "<user_request>",
    request.user_input || "",
    "</user_request>",
  ].join("\n");
}

function emitTurnItems(requestId, turn) {
  for (const item of turn.items || []) {
    if (item.type !== "agent_message") {
      emit(requestId, { type: "item.completed", item });
    }
  }
  if (turn.usage) {
    emit(requestId, { type: "turn.completed", usage: turn.usage });
  }
}

async function runStructuredTurn(requestId, input) {
  const turn = await thread.run(input, { outputSchema: actionSchema });
  emitTurnItems(requestId, turn);
  let action;
  try {
    action = JSON.parse(turn.finalResponse);
  } catch (error) {
    throw new Error(`Codex returned invalid structured action: ${turn.finalResponse}`, {
      cause: error,
    });
  }
  emit(requestId, {
    type: "item.completed",
    item: {
      id: `summary-${Date.now()}`,
      type: "reasoning",
      text: action.summary || "",
    },
  });
  return action;
}

function executeFilmTool(requestId, action) {
  if (!filmToolNames.includes(action.tool)) {
    throw new Error(`Unknown film tool: ${action.tool}`);
  }
  let argumentsValue;
  try {
    argumentsValue = JSON.parse(action.arguments_json || "{}");
  } catch (error) {
    throw new Error(`Invalid arguments_json for ${action.tool}`, { cause: error });
  }
  const payload = runExecutor(
    [],
    {
      tool: action.tool,
      arguments: argumentsValue,
      project_id: activeProjectId || null,
    },
    30 * 60 * 1000,
  );
  if (payload.active_project_id) {
    activeProjectId = payload.active_project_id;
  }
  emit(requestId, {
    type: "item.completed",
    item: {
      id: `film-tool-${Date.now()}`,
      type: "film_tool_call",
      server: "vibefilming",
      tool: action.tool,
      arguments: argumentsValue,
      result: {
        content: [{ type: "text", text: JSON.stringify(payload.data) }],
        structured_content: {
          data: payload.data,
          active_project_id: activeProjectId || null,
        },
      },
      status: "completed",
    },
  });
  return payload;
}

async function handleRequest(request) {
  if (!thread) {
    thread = codex.startThread({
      model,
      workingDirectory: root,
      skipGitRepoCheck: false,
      sandboxMode,
      networkAccessEnabled: true,
      approvalPolicy: "never",
      modelReasoningEffort: reasoningEffort,
      additionalDirectories: [path.join(root, "projects"), path.join(root, "temp")],
    });
  }

  let input = initialized ? request.user_input || "" : buildFirstPrompt(request);
  if ((request.images || []).length) {
    input = [
      { type: "text", text: input },
      ...request.images.map((image) => ({ type: "local_image", path: image })),
    ];
  }
  initialized = true;
  for (let step = 1; step <= 100; step += 1) {
    const action = await runStructuredTurn(request.request_id, input);
    if (action.kind === "final") {
      emit(request.request_id, {
        type: "item.completed",
        item: {
          id: `final-${Date.now()}`,
          type: "agent_message",
          text: action.response || "",
        },
      });
      emit(request.request_id, { type: "bridge.completed", thread_id: thread.id });
      return;
    }
    if (action.kind !== "film_tool") {
      throw new Error(`Unsupported Codex action kind: ${action.kind}`);
    }
    const payload = executeFilmTool(request.request_id, action);
    input = [
      `<film_tool_result name="${action.tool}">`,
      JSON.stringify(payload.data),
      "</film_tool_result>",
      "Continue the original user request. Return the next structured action.",
    ].join("\n");
  }
  throw new Error("Codex film action loop exceeded 100 steps");
}

const input = readline.createInterface({
  input: process.stdin,
  crlfDelay: Infinity,
});

for await (const line of input) {
  if (!line.trim()) {
    continue;
  }
  let request;
  try {
    request = JSON.parse(line);
    await handleRequest(request);
  } catch (error) {
    emit(request?.request_id || null, {
      type: "bridge.failed",
      message: error instanceof Error ? error.stack || error.message : String(error),
    });
  }
}
