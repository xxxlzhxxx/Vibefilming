import { Codex } from "@openai/codex-sdk";
import fs from "node:fs/promises";
import path from "node:path";

const [projectDir, specPath, outputPath] = process.argv.slice(2);

if (!projectDir || !specPath || !outputPath) {
  console.error("Usage: node codex_game_agent_runner.mjs <projectDir> <specPath> <outputPath>");
  process.exit(2);
}

const spec = JSON.parse(await fs.readFile(specPath, "utf8"));
const template = spec.template || {};
const isInteractiveDrama = template.template_id === "branching_cinema";
const codexHome = path.join(projectDir, ".codex-runtime");
await fs.mkdir(codexHome, { recursive: true });

// The SDK writes SQLite state into CODEX_HOME. Use a project-local writable
// directory while reusing the existing local login when present.
const sharedAuth = path.join(process.env.HOME || "", ".codex", "auth.json");
const localAuth = path.join(codexHome, "auth.json");
try {
  await fs.access(localAuth);
} catch {
  try {
    await fs.symlink(sharedAuth, localAuth);
  } catch {
    // API-key based SDK setups do not need an auth.json file.
  }
}
const dramaContract = spec.interactive_drama_contract || {};
const dramaRequirements = isInteractiveDrama ? `
INTERACTIVE DRAMA REQUIREMENTS:
- You are also the drama writer. Create project-root drama_bible.json and story_graph.json.
  - story_graph.json must use schema "${dramaContract.runtime_schema}" and template_id "${dramaContract.runtime_template_id}".
- Write an original complete short drama from the user's brief: 8-14 named nodes, one start_node, at least 3 endings, and meaningful branching choices.
  - Every non-ending node must have exactly 2 choices. Ending nodes must have no choices.
  - The only valid state variables are ${JSON.stringify(dramaContract.allowed_variables || [])}. Do not introduce any other variable anywhere in story_graph.json, including initial_state, effects, conditions, labels, or narrative variables.
  - In particular, never use noise, evidence, mercy, or any undeclared variable.
  - Each choice effects object may only change the valid state variables. Each condition may only reference those variables and may use only these operators: ${JSON.stringify(dramaContract.condition_ops || [])}.
  - Choices must have text and next; effects and conditions are optional. Do not add more than ${dramaContract.max_choices_per_node} choices to any node.
- Each node must have title, subtitle, duration, mood, and asset_requirements { scene, continuity_refs }.
- drama_bible.json must define logline, theme, visual_style, narrative variables, and ending intent.
  - Use the exact top-level keys "characters", "locations", and "props" for public visual continuity settings. Each must be an object keyed by a stable short name used in node continuity_refs.
  - characters must describe role and stable appearance; locations must describe spatial and lighting continuity; props must describe every recurring plot object.
- game_framework must load story_graph.json at runtime and run the actual generated graph. Do not hardcode an unrelated demo graph.
- Framework UI must feel like a polished interactive short-drama player: cinematic stage, readable dialogue, choice timing, state feedback and restart.
  - playtest.mjs must validate node links, variable names, condition operators, the two-choice limit, and ensure every ending is reachable from start_node.
` : "";

const prompt = `
You are the sole implementation agent inside VibeFilming.
Your output is the actual game, not a prototype shell, mockup, landing page, or static demo.

User brief:
${spec.brief}

Game template:
${JSON.stringify(template, null, 2)}

Hard requirements:
- Work only inside ${projectDir}
- Create these files exactly:
  - game_framework/index.html
  - game_framework/style.css
  - game_framework/game.js
  - game_framework/framework_manifest.json
  - game_framework/playtest.mjs
- Do not generate images, videos, audio, or call external media services.
- Use replaceable local placeholder asset slots for future generated media.
- Implement every system in template.required_systems as executable game state and behavior.
- Implement the full template.core_loop. A button that changes text is not sufficient.
- Include start/restart, clear player feedback, loss/failure and win/end states.
- Persist all game logic in game.js. Do not rely on external packages, CDNs, build tools, or remote assets.
- Avoid build tools and package installs. Plain HTML/CSS/JS is preferred.
- framework_manifest.json must include:
  schema, title, template_id, entry, asset_slots, gameplay_summary, required_systems, generated_by.
- The UI must have a deliberate game-specific visual direction, strong hierarchy, proper HUD and responsive layout.
- Write playtest.mjs using Node built-ins only. It must assert:
  1. all required project files exist,
  2. framework_manifest.required_systems covers every template.required_systems item,
  3. game.js exports or contains the executable systems,
  4. a deterministic simulation reaches at least one state transition and one terminal state.
- Run: node game_framework/playtest.mjs yourself. If it fails, repair the game and rerun it until it passes.
${dramaRequirements}

Do not stop until the game is implemented and playtest passes.
Before changing anything, inspect the existing project files. If a previous
attempt already created drama_bible.json, story_graph.json, or game_framework,
preserve the working implementation and only complete or repair missing
requirements, especially playtest.mjs and framework_manifest.json.
After writing files, return a concise report.
`;

const schema = {
  type: "object",
  properties: {
    status: { type: "string", enum: ["done", "failed"] },
    summary: { type: "string" },
    files: { type: "array", items: { type: "string" } },
  },
  required: ["status", "summary", "files"],
  additionalProperties: false,
};

try {
  const codex = new Codex({
    env: {
      ...process.env,
      CODEX_HOME: codexHome,
    },
  });
  const thread = codex.startThread({
    workingDirectory: projectDir,
    skipGitRepoCheck: true,
    sandboxMode: "danger-full-access",
    approvalPolicy: "never",
  });
  const turn = await thread.run(prompt, { outputSchema: schema });
  let agentResponse = {};
  try {
    agentResponse = JSON.parse(turn.finalResponse);
  } catch {
    agentResponse = { status: "failed", summary: "Codex did not return valid structured output.", files: [] };
  }
  const result = {
    mode: "codex_sdk",
    status: agentResponse.status === "done" ? "done" : "failed",
    summary: agentResponse.summary || "",
    files: agentResponse.files || [],
    final_response: turn.finalResponse,
    items_count: Array.isArray(turn.items) ? turn.items.length : 0,
  };
  await fs.mkdir(path.dirname(outputPath), { recursive: true });
  await fs.writeFile(outputPath, JSON.stringify(result, null, 2), "utf8");
  if (result.status !== "done") {
    console.error(result.summary || "Codex agent reported failure");
    process.exit(1);
  }
} catch (error) {
  await fs.mkdir(path.dirname(outputPath), { recursive: true });
  await fs.writeFile(outputPath, JSON.stringify({
    mode: "codex_sdk",
    status: "failed",
    error: error && error.stack ? error.stack : String(error),
  }, null, 2), "utf8");
  console.error(error && error.stack ? error.stack : String(error));
  process.exit(1);
}
