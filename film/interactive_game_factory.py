"""Create a playable interactive game project without generating media assets."""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import subprocess
import threading
import time
import traceback
import webbrowser
from html import escape
from pathlib import Path
from typing import Any

from . import interactive_runtime
from . import workspace as ws


def _safe_title(brief: str) -> str:
    text = re.sub(r"\s+", " ", brief.strip())
    return text[:18] or "未命名互动影游"


def _json_clone(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value, ensure_ascii=False))


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


GAME_DESIGN_TEMPLATES: dict[str, dict[str, Any]] = {
    "tower_defense": {
        "template_id": "tower_defense",
        "name": "塔防",
        "description": "路线、波次、塔位、金币、升级和基地血量驱动的即时策略小游戏。",
        "core_loop": ["布置防御", "开始波次", "击败敌人获得金币", "升级或补塔", "守住基地"],
        "required_systems": ["path", "waves", "tower_slots", "projectiles", "economy", "base_health"],
        "asset_slots": ["map_background", "enemy_sprite", "tower_sprite", "projectile_fx", "ui_icons"],
    },
    "card_battle": {
        "template_id": "card_battle",
        "name": "卡牌对战",
        "description": "抽牌、能量、出牌、敌方意图和回合结算驱动的轻量卡牌战斗。",
        "core_loop": ["抽牌", "消耗能量出牌", "结算攻击/防御/效果", "敌方行动", "进入下一回合"],
        "required_systems": ["deck", "hand", "energy", "enemy_intent", "turn_resolution", "discard"],
        "asset_slots": ["card_art", "player_avatar", "enemy_avatar", "battle_background", "effect_icons"],
    },
    "branching_cinema": {
        "template_id": "branching_cinema",
        "name": "互动影游",
        "description": "视频/场景节点、状态变量和选择条件驱动的叙事互动游戏。",
        "core_loop": ["观看场景", "做出选择", "改变状态", "进入下一节点", "抵达结局"],
        "required_systems": ["story_nodes", "choices", "state_variables", "conditions", "endings"],
        "asset_slots": ["scene_video", "scene_poster", "character_reference", "location_reference"],
    },
}


def choose_game_template(brief: str, template_id: str | None = None) -> dict[str, Any]:
    if template_id and template_id in GAME_DESIGN_TEMPLATES:
        return _json_clone(GAME_DESIGN_TEMPLATES[template_id])
    text = brief.lower()
    if any(word in text for word in ("塔防", "防守", "守塔", "tower", "defense")):
        return _json_clone(GAME_DESIGN_TEMPLATES["tower_defense"])
    if any(word in text for word in ("卡牌", "牌组", "抽牌", "card", "deck")):
        return _json_clone(GAME_DESIGN_TEMPLATES["card_battle"])
    return _json_clone(GAME_DESIGN_TEMPLATES["branching_cinema"])


def build_story_graph_from_brief(brief: str, template_id: str = "branching_cinema_v1") -> dict[str, Any]:
    """Build a deterministic story graph for testing the game production pipeline."""
    title = _safe_title(brief)
    premise = brief.strip() or "一段互动悬疑短片"
    return {
        "schema": "vibefilming.interactive_story.v1",
        "template_id": template_id,
        "title": title,
        "logline": f"基于「{premise}」生成的无素材可玩剧情，用来测试互动影游生产链路。",
        "start_node": "opening",
        "nodes": {
            "opening": {
                "title": "开场抉择",
                "subtitle": f"主角进入「{title}」的核心事件，必须立刻选择行动方式。",
                "duration": 8,
                "mood": "建立世界观 / 给出目标 / 第一次选择",
                "asset_requirements": {
                    "scene": f"表现「{premise}」的开场场景，清楚交代主角、目标和压力。",
                    "continuity_refs": ["protagonist", "main_location", "core_goal"],
                },
                "choices": [
                    {"id": "act_now", "text": "主动推进", "next": "direct_path", "effects": {"courage": 1}},
                    {"id": "observe", "text": "先观察局势", "next": "investigate_path", "effects": {"clue": 1}},
                ],
            },
            "direct_path": {
                "title": "正面推进",
                "subtitle": "主角选择直接面对问题，因此更快接触到风险。",
                "duration": 9,
                "mood": "节奏加快 / 冲突升级 / 信息不完整",
                "asset_requirements": {
                    "scene": "主角快速行动并遭遇第一个阻碍，保持开场设定的一致性。",
                    "continuity_refs": ["protagonist", "main_location", "core_goal"],
                },
                "choices": [
                    {"id": "trust_other", "text": "相信同伴", "next": "ally_scene", "effects": {"trust": 1}},
                    {"id": "push_alone", "text": "独自继续", "next": "risk_scene", "effects": {"courage": 1, "trust": -1}},
                ],
            },
            "investigate_path": {
                "title": "调查线索",
                "subtitle": "主角暂缓行动，先寻找能改变判断的线索。",
                "duration": 9,
                "mood": "细节观察 / 信息拼图 / 暗线浮现",
                "asset_requirements": {
                    "scene": "主角调查环境中的关键细节，画面要突出线索和因果。",
                    "continuity_refs": ["protagonist", "main_location", "clue_object"],
                },
                "choices": [
                    {"id": "trace_clue", "text": "追查来源", "next": "clue_scene", "effects": {"clue": 1}},
                    {"id": "hide_clue", "text": "保留线索", "next": "risk_scene", "effects": {"clue": 1, "trust": -1}},
                ],
            },
            "clue_scene": {
                "title": "线索反转",
                "subtitle": "新证据改变了事件的表面含义，也暴露出同伴掌握的信息。",
                "duration": 9,
                "mood": "认知反转 / 关系试探 / 真相逼近",
                "asset_requirements": {
                    "scene": "用可辨认的关键物件呈现线索反转，并延续调查场景的空间关系。",
                    "continuity_refs": ["protagonist", "ally", "clue_object"],
                },
                "choices": [
                    {"id": "share_discovery", "text": "公开发现", "next": "ally_scene", "effects": {"trust": 1, "clue": 1}},
                    {"id": "test_theory", "text": "独自验证", "next": "risk_scene", "effects": {"courage": 1, "clue": 1}},
                ],
            },
            "ally_scene": {
                "title": "同伴加入",
                "subtitle": "信任带来协作，但也让主角暴露更多真实动机。",
                "duration": 10,
                "mood": "关系推进 / 信息交换 / 第二层选择",
                "asset_requirements": {
                    "scene": "主角与同伴形成协作关系，角色站位和服装保持一致。",
                    "continuity_refs": ["protagonist", "ally", "main_location"],
                },
                "choices": [
                    {
                        "id": "combine_plan",
                        "text": "合并计划",
                        "next": "reveal_scene",
                        "effects": {"trust": 1},
                        "condition": {"trust": {"gte": 1}, "clue": {"gte": 1}},
                    },
                    {"id": "split_up", "text": "分头行动", "next": "open_end", "effects": {"courage": 1}},
                ],
            },
            "risk_scene": {
                "title": "高风险节点",
                "subtitle": "主角推进过深，必须在继续冒险和止损之间做决定。",
                "duration": 10,
                "mood": "压迫感 / 倒计时 / 后果显性化",
                "asset_requirements": {
                    "scene": "主角处于高压场景，视觉上体现风险逼近。",
                    "continuity_refs": ["protagonist", "main_location", "danger_sign"],
                },
                "choices": [
                    {
                        "id": "take_risk",
                        "text": "继续冒险",
                        "next": "reveal_scene",
                        "effects": {"courage": 1},
                        "condition": {"courage": {"gte": 2}},
                    },
                    {"id": "stop_loss", "text": "及时止损", "next": "bad_end", "effects": {"trust": -1}},
                ],
            },
            "reveal_scene": {
                "title": "真相揭晓",
                "subtitle": "主角抵达事件核心，必须决定如何使用已经获得的真相。",
                "duration": 11,
                "mood": "谜底揭示 / 最终抉择 / 后果集中",
                "asset_requirements": {
                    "scene": "揭示核心真相，回收开场目标、关键线索和角色关系。",
                    "continuity_refs": ["protagonist", "ally", "clue_object", "core_goal"],
                },
                "choices": [
                    {"id": "finish_goal", "text": "完成目标", "next": "true_end", "effects": {"courage": 1}},
                    {"id": "leave_question", "text": "保留秘密", "next": "open_end", "effects": {"clue": 1}},
                ],
            },
            "true_end": {
                "title": "完整结局",
                "subtitle": "主角把行动、信任和线索串联起来，完成真正目标。",
                "duration": 12,
                "mood": "分支回收 / 情绪释放 / 明确胜利",
                "asset_requirements": {
                    "scene": "主角完成目标，回收前面选择造成的变化。",
                    "continuity_refs": ["protagonist", "core_goal", "resolution"],
                },
                "ending": "true",
                "ending_label": "完整结局",
                "choices": [],
            },
            "open_end": {
                "title": "开放结局",
                "subtitle": "主角推进了事件，但仍留下一个未解决的问题。",
                "duration": 8,
                "mood": "留白 / 余韵 / 可接第二章",
                "asset_requirements": {
                    "scene": "阶段性胜利，但画面留下新的悬念。",
                    "continuity_refs": ["protagonist", "unresolved_question"],
                },
                "ending": "open",
                "ending_label": "开放结局",
                "choices": [],
            },
            "bad_end": {
                "title": "代价结局",
                "subtitle": "关键关系破裂，主角提前结束事件并承担代价。",
                "duration": 8,
                "mood": "失落 / 反思 / 冷处理",
                "asset_requirements": {
                    "scene": "主角独自离场，明确展示选择带来的代价。",
                    "continuity_refs": ["protagonist", "main_location", "cost"],
                },
                "ending": "bad",
                "ending_label": "代价结局",
                "choices": [],
            },
        },
    }


def build_drama_bible_from_brief(brief: str, story_graph: dict[str, Any]) -> dict[str, Any]:
    """Build the continuity and intent contract shared by all story branches."""
    premise = brief.strip() or "一段互动悬疑短片"
    return {
        "schema": "vibefilming.drama_bible.v1",
        "title": story_graph.get("title") or _safe_title(brief),
        "logline": f"围绕「{premise}」，主角通过行动、信任与线索决定事件的结局。",
        "theme": "真相的价值取决于人如何行动，以及愿意信任谁。",
        "characters": {
            "protagonist": "事件的直接参与者；外在目标明确，但会被选择逐步揭示真实动机。",
            "ally": "掌握部分关键信息的潜在同伴；关系随 trust 状态变化。",
            "opposing_force": "阻止主角接近真相的压力来源，可由人物、机构或环境承担。",
        },
        "locations": {
            "main_location": f"承载「{premise}」主要事件的核心空间。",
            "hidden_space": "用于揭示关键线索和最终真相的受限空间。",
        },
        "props": {
            "core_goal": f"代表「{premise}」中主角必须完成或保护的核心目标。",
            "clue_object": "能够反复出镜并推动判断变化的关键线索物件。",
            "danger_sign": "风险逼近时出现的稳定视觉信号或警示物。",
            "resolution": "完整结局中用于确认目标达成的结果物件。",
            "unresolved_question": "开放结局中留下后续悬念的可识别线索。",
            "cost": "代价结局中明确呈现损失后果的物件或状态标记。",
        },
        "visual_style": "写实电影感，清晰的空间关系与可复用角色造型；分支变化主要通过表演、光线和关键物件表达。",
        "variables": {
            "courage": {"initial": 0, "meaning": "主角承担风险并主动推进的程度"},
            "trust": {"initial": 0, "meaning": "主角与同伴建立协作关系的程度"},
            "clue": {"initial": 0, "meaning": "主角掌握并理解关键证据的程度"},
        },
        "ending_intent": {
            "true": "行动、关系和线索得到完整回收。",
            "open": "目标部分达成，同时保留可延展的新问题。",
            "bad": "选择造成明确代价，让玩家理解失败的因果。",
        },
    }


def build_placeholder_asset_manifest(story_graph: dict[str, Any]) -> dict[str, Any]:
    nodes = {
        node_id: {
            "status": "skipped",
            "video": "",
            "notes": "互动剧 story-only 阶段跳过素材生成。",
        }
        for node_id in story_graph.get("nodes", {}).keys()
    }
    return {
        "schema": "vibefilming.asset_manifest.v1",
        "story_title": story_graph.get("title", "未命名互动影游"),
        "status": "skipped",
        "consistency_bible": {
            "visual_style": "素材未生成。后续生成时应保持统一色调、镜头质感和界面包装。",
            "characters": {
                "protagonist": "主角基准设定由后续素材生成阶段补齐，所有节点必须复用同一参考。",
                "ally": "同伴角色如出现，必须保持服装、年龄和表演气质一致。",
            },
            "locations": {
                "main_location": "主场景空间关系由后续素材生成阶段建立，分支节点不得随意改变空间方向。",
            },
        },
        "nodes": nodes,
    }


def build_agent_spec(brief: str, game_template: dict[str, Any], project_dir: Path) -> dict[str, Any]:
    spec = {
        "schema": "vibefilming.game_agent_spec.v1",
        "brief": brief,
        "template": game_template,
        "output_dir": "game_framework",
        "requirements": [
            "生成一个完整、可直接打开的前端小游戏，不调用素材生成模型。",
            "必须包含 index.html、style.css、game.js、framework_manifest.json、playtest.mjs。",
            "完整实现 template.required_systems 和 template.core_loop，不能只生成静态页面或演示卡片。",
            "必须有开始、重开、胜利、失败或结束状态，且核心状态变化由真实游戏逻辑驱动。",
            "所有图片、音频、视频位置使用清晰的 placeholder/asset slot，后续能被素材层替换。",
            "必须提供可手动 playtest 的按钮/交互入口，并提供 Node 可运行的 playtest.mjs。",
            "UI 必须是完成度高的游戏界面，具有明确视觉方向，不能使用通用 AI 落地页风格。",
        ],
        "test_contract": {
            "required_files": [
                "game_framework/index.html",
                "game_framework/style.css",
                "game_framework/game.js",
                "game_framework/framework_manifest.json",
                "game_framework/playtest.mjs",
            ],
            "forbidden": ["node_modules", "dist-only output", "remote image dependency"],
        },
        "project_dir": str(project_dir),
    }
    if game_template["template_id"] == "branching_cinema":
        runtime_template = interactive_runtime.BRANCHING_CINEMA_TEMPLATE
        spec["interactive_drama_contract"] = {
            "required_files": ["drama_bible.json", "story_graph.json"],
            "min_nodes": 8,
            "min_endings": 3,
            "requires_reachable_endings": True,
            "requires_asset_requirements": True,
            "runtime_schema": "vibefilming.interactive_story.v1",
            "runtime_template_id": "branching_cinema_v1",
            "allowed_variables": list(runtime_template["variables"].keys()),
            "variable_defaults": {
                key: value["initial"]
                for key, value in runtime_template["variables"].items()
            },
            "condition_ops": runtime_template["choice_rules"]["condition_ops"],
            "max_choices_per_node": runtime_template["choice_rules"]["max_choices"],
        }
    return spec


def _framework_html(title: str, template: dict[str, Any]) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)}</title>
  <link rel="stylesheet" href="./style.css">
</head>
<body data-template="{escape(template['template_id'])}">
  <main class="shell">
    <section class="hud">
      <div>
        <p class="eyebrow">{escape(template['name'])} / Codex Game Framework</p>
        <h1>{escape(title)}</h1>
        <p>{escape(template['description'])}</p>
      </div>
      <button id="start">开始测试</button>
    </section>
    <section id="board" class="board"></section>
    <section class="panel">
      <h2>Playtest Log</h2>
      <ol id="log"></ol>
    </section>
  </main>
  <script src="./game.js"></script>
</body>
</html>
"""


def _framework_css() -> str:
    return """*{box-sizing:border-box}body{margin:0;min-height:100vh;background:#111;color:#f7efe2;font-family:ui-sans-serif,system-ui,sans-serif}.shell{width:min(1180px,calc(100vw - 32px));margin:0 auto;padding:28px}.hud{display:flex;justify-content:space-between;gap:24px;align-items:end;padding:22px;border:1px solid #3a3328;border-radius:22px;background:linear-gradient(135deg,#211b14,#151515)}.eyebrow{color:#dba85d;font-size:12px;font-weight:800;letter-spacing:.16em;text-transform:uppercase}h1{margin:6px 0 8px;font-size:38px}p{color:#bfb3a1;line-height:1.6}button{border:0;border-radius:14px;padding:13px 18px;background:#dba85d;color:#1a1309;font-weight:900;cursor:pointer}.board{position:relative;margin-top:18px;min-height:460px;border:1px solid #332d25;border-radius:24px;background:radial-gradient(circle at 20% 20%,#35435c,transparent 24%),linear-gradient(135deg,#1b2430,#101114);overflow:hidden}.slot,.enemy,.tower,.card{position:absolute;border-radius:16px;display:grid;place-items:center;font-weight:900}.slot{width:84px;height:84px;border:1px dashed #dba85d66;color:#dba85d}.enemy{width:42px;height:42px;background:#d95f4f;color:white}.tower{width:64px;height:64px;background:#7fbf8f;color:#08120c}.card{position:static;min-height:118px;padding:12px;background:#f3dfb0;color:#19130d}.panel{margin-top:18px;padding:18px;border:1px solid #332d25;border-radius:18px;background:#191713}li{margin:8px 0;color:#cfc2ad}"""


def _framework_js(template: dict[str, Any]) -> str:
    if template["template_id"] == "card_battle":
        return """const board=document.getElementById('board'),log=document.getElementById('log');let hp=30,enemy=24,energy=3,turn=1;const cards=['打击','防御','洞察','重击'];function note(t){const li=document.createElement('li');li.textContent=t;log.prepend(li)}function draw(){board.innerHTML='';cards.forEach((c,i)=>{const el=document.createElement('button');el.className='card';el.style.left=(24+i*150)+'px';el.style.top='40px';el.textContent=c;el.onclick=()=>play(c);board.appendChild(el)});note(`第 ${turn} 回合：能量 ${energy}，敌方生命 ${enemy}`)}function play(c){if(energy<=0)return note('能量不足');energy--;if(c.includes('击'))enemy-=c==='重击'?9:5;if(c==='洞察')energy++;note(`打出 ${c}，敌方生命 ${enemy}`);if(enemy<=0)return note('胜利：框架测试通过')}document.getElementById('start').onclick=()=>{turn=1;energy=3;enemy=24;draw()}"""
    if template["template_id"] == "tower_defense":
        return """const board=document.getElementById('board'),log=document.getElementById('log');let gold=120,base=10,wave=0;function note(t){const li=document.createElement('li');li.textContent=t;log.prepend(li)}function setup(){board.innerHTML='';for(let i=0;i<5;i++){const s=document.createElement('button');s.className='slot';s.style.left=(80+i*150)+'px';s.style.top=(120+(i%2)*130)+'px';s.textContent='塔位';s.onclick=()=>{if(gold>=40){gold-=40;s.className='tower';s.textContent='塔';note('建造防御塔，金币 '+gold)}};board.appendChild(s)}note('地图初始化：点击塔位建塔')}function runWave(){wave++;note('第 '+wave+' 波开始');for(let i=0;i<6;i++){const e=document.createElement('div');e.className='enemy';e.textContent='敌';e.style.left='20px';e.style.top=(40+i*58)+'px';board.appendChild(e);let x=20;const id=setInterval(()=>{x+=18;e.style.left=x+'px';if(x>980){clearInterval(id);e.remove();base--;note('漏怪，基地生命 '+base)}if(document.querySelector('.tower')&&x>420){clearInterval(id);e.remove();gold+=15;note('击败敌人，金币 '+gold)}},180)}}document.getElementById('start').onclick=()=>{if(!board.children.length)setup();runWave()}"""
    return """const board=document.getElementById('board'),log=document.getElementById('log');let state={courage:0,clue:0,node:'opening'};const nodes={opening:['调查线索','正面行动'],branch:['继续深入','保守撤离'],end:['重新开始']};function note(t){const li=document.createElement('li');li.textContent=t;log.prepend(li)}function render(){board.innerHTML='';(nodes[state.node]||nodes.end).forEach((text,i)=>{const b=document.createElement('button');b.className='card';b.style.margin='24px';b.textContent=text;b.onclick=()=>{if(state.node==='opening'){state.node='branch';state.clue+=i===0?1:0;state.courage+=i===1?1:0}else if(state.node==='branch'){state.node='end'}else{state={courage:0,clue:0,node:'opening'}};note(`${text} / courage=${state.courage} clue=${state.clue}`);render()};board.appendChild(b)})}document.getElementById('start').onclick=render"""


def _write_mock_framework(project_dir: Path, brief: str, template: dict[str, Any]) -> dict[str, Any]:
    framework_dir = project_dir / "game_framework"
    framework_dir.mkdir(parents=True, exist_ok=True)
    title = _safe_title(brief)
    (framework_dir / "index.html").write_text(_framework_html(title, template), encoding="utf-8")
    (framework_dir / "style.css").write_text(_framework_css(), encoding="utf-8")
    (framework_dir / "game.js").write_text(_framework_js(template), encoding="utf-8")
    (framework_dir / "playtest.mjs").write_text(
        """import fs from "node:fs";
for (const file of ["index.html", "style.css", "game.js", "framework_manifest.json"]) {
  if (!fs.existsSync(file)) throw new Error(`missing ${file}`);
}
const source = fs.readFileSync("game.js", "utf8");
if (!source.includes("onclick") && !source.includes("addEventListener")) {
  throw new Error("game.js has no interactive control");
}
console.log("mock framework playtest passed");
""",
        encoding="utf-8",
    )
    manifest = {
        "schema": "vibefilming.game_framework_manifest.v1",
        "title": title,
        "template_id": template["template_id"],
        "entry": "game_framework/index.html",
        "asset_slots": template.get("asset_slots", []),
        "required_systems": template.get("required_systems", []),
        "generated_by": "mock_runner",
    }
    _write_json(framework_dir / "framework_manifest.json", manifest)
    if template["template_id"] == "branching_cinema":
        _write_json(project_dir / "drama_bible.json", {
            "schema": "vibefilming.drama_bible.v1",
            "logline": brief,
            "theme": "选择与代价",
            "characters": {"protagonist": "待素材阶段锁定角色视觉设定"},
            "locations": {"main_location": "待素材阶段锁定场景视觉设定"},
            "props": {"core_clue": "待素材阶段锁定关键道具视觉设定"},
            "visual_style": "待素材阶段锁定统一镜头与色彩风格",
            "ending_intent": ["真相", "代价", "余韵"],
            "generated_by": "mock_runner",
        })
    return {"mode": "mock", "summary": "本地 fallback runner 生成了可交互框架。", "manifest": manifest}


def _run_codex_sdk(project_dir: Path, spec_path: Path, timeout: int = 600) -> dict[str, Any]:
    runner = Path(__file__).resolve().parent / "codex_game_agent_runner.mjs"
    output_path = project_dir / "logs" / "codex_game_agent_result.json"
    command = ["node", str(runner), str(project_dir), str(spec_path), str(output_path)]
    proc = subprocess.run(command, cwd=project_dir, text=True, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Codex SDK failed").strip()[:4000])
    if output_path.exists():
        return json.loads(output_path.read_text(encoding="utf-8"))
    return {"mode": "codex", "summary": proc.stdout.strip()}


def run_game_framework_agent(project_dir: Path, spec_path: Path, brief: str, template: dict[str, Any]) -> dict[str, Any]:
    mode = os.environ.get("VIBEFILMING_CODEX_MODE", "sdk").strip().lower()
    if mode == "mock":
        return _write_mock_framework(project_dir, brief, template)
    result = _run_codex_sdk(project_dir, spec_path)
    result.setdefault("mode", "codex_sdk")
    if result.get("status") == "failed":
        raise RuntimeError(result.get("error") or "Codex SDK agent failed")
    return result


def test_game_framework(project_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
    checks = []
    ok = True
    for rel in spec["test_contract"]["required_files"]:
        path = project_dir / rel
        exists = path.is_file()
        checks.append({"path": rel, "status": "pass" if exists else "fail"})
        ok = ok and exists
    index = project_dir / "game_framework" / "index.html"
    game_js = project_dir / "game_framework" / "game.js"
    if index.exists():
        text = index.read_text(encoding="utf-8")
        has_script = "game.js" in text
        checks.append({"path": "game_framework/index.html", "assert": "loads game.js", "status": "pass" if has_script else "fail"})
        ok = ok and has_script
    if game_js.exists():
        text = game_js.read_text(encoding="utf-8")
        has_interaction = "onclick" in text or "addEventListener" in text
        checks.append({"path": "game_framework/game.js", "assert": "has interaction", "status": "pass" if has_interaction else "fail"})
        ok = ok and has_interaction
    framework_manifest_path = project_dir / "game_framework" / "framework_manifest.json"
    if framework_manifest_path.exists():
        try:
            framework_manifest = json.loads(framework_manifest_path.read_text(encoding="utf-8"))
            expected = set((spec.get("template") or {}).get("required_systems") or [])
            declared = set(framework_manifest.get("required_systems") or [])
            systems_ok = expected.issubset(declared)
            checks.append({
                "path": "game_framework/framework_manifest.json",
                "assert": "declares all required gameplay systems",
                "status": "pass" if systems_ok else "fail",
                "missing": sorted(expected - declared),
            })
            ok = ok and systems_ok
        except (OSError, json.JSONDecodeError) as exc:
            checks.append({
                "path": "game_framework/framework_manifest.json",
                "assert": "valid JSON gameplay manifest",
                "status": "fail",
                "error": str(exc),
            })
            ok = False
    playtest = project_dir / "game_framework" / "playtest.mjs"
    if playtest.exists():
        proc = subprocess.run(
            ["node", str(playtest)],
            cwd=project_dir / "game_framework",
            capture_output=True,
            text=True,
            timeout=30,
        )
        status = "pass" if proc.returncode == 0 else "fail"
        checks.append({
            "path": "game_framework/playtest.mjs",
            "assert": "node playtest passes",
            "status": status,
            "output": (proc.stdout or proc.stderr).strip()[-500:],
        })
        ok = ok and proc.returncode == 0
    report = {
        "schema": "vibefilming.game_playtest_report.v1",
        "status": "passed" if ok else "failed",
        "checks": checks,
        "tested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _write_json(project_dir / "game_playtest_report.json", report)
    return report


def test_interactive_drama(project_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
    contract = spec.get("interactive_drama_contract") or {}
    checks: list[dict[str, Any]] = []
    story_path = project_dir / "story_graph.json"
    bible_path = project_dir / "drama_bible.json"
    story: dict[str, Any] = {}
    bible: dict[str, Any] = {}
    try:
        story = json.loads(story_path.read_text(encoding="utf-8"))
    except Exception as exc:
        checks.append({"assert": "valid story_graph.json", "status": "fail", "error": str(exc)})
    try:
        loaded_bible = json.loads(bible_path.read_text(encoding="utf-8"))
        if not isinstance(loaded_bible, dict):
            raise ValueError("drama bible root must be an object")
        bible = loaded_bible
        checks.append({"assert": "valid drama_bible.json", "status": "pass"})
    except Exception as exc:
        checks.append({"assert": "valid drama_bible.json", "status": "fail", "error": str(exc)})
    if bible:
        characters = bible.get("characters") or bible.get("character_bible")
        locations = bible.get("locations") or bible.get("location_bible")
        props = bible.get("props") or bible.get("prop_bible")
        checks.extend([
            {"assert": "drama bible has characters", "status": "pass" if isinstance(characters, (dict, list)) and bool(characters) else "fail"},
            {"assert": "drama bible has locations", "status": "pass" if isinstance(locations, (dict, list)) and bool(locations) else "fail"},
            {"assert": "drama bible has props", "status": "pass" if isinstance(props, (dict, list)) and bool(props) else "fail"},
            {"assert": "drama bible has visual_style", "status": "pass" if isinstance(bible.get("visual_style"), str) and bool(bible["visual_style"].strip()) else "fail"},
        ])
    nodes = story.get("nodes") if isinstance(story.get("nodes"), dict) else {}
    start = story.get("start_node")
    endings = [node_id for node_id, node in nodes.items() if isinstance(node, dict) and node.get("ending")]
    checks.extend([
        {"assert": f"at least {contract.get('min_nodes', 8)} story nodes", "status": "pass" if len(nodes) >= contract.get("min_nodes", 8) else "fail"},
        {"assert": "start node exists", "status": "pass" if start in nodes else "fail"},
        {"assert": f"at least {contract.get('min_endings', 3)} endings", "status": "pass" if len(endings) >= contract.get("min_endings", 3) else "fail"},
    ])
    for node_id, node in nodes.items():
        if not isinstance(node, dict):
            checks.append({"assert": f"{node_id} is object", "status": "fail"})
            continue
        required = ("title", "subtitle", "duration", "mood", "asset_requirements")
        missing = [key for key in required if key not in node]
        checks.append({"assert": f"{node_id} has drama fields", "status": "pass" if not missing else "fail", "missing": missing})
        duration = node.get("duration")
        duration_valid = (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and math.isfinite(float(duration))
            and float(duration) > 0
        )
        checks.append({"assert": f"{node_id} has valid duration", "status": "pass" if duration_valid else "fail"})
        if not node.get("ending"):
            choices = node.get("choices", [])
            valid = isinstance(choices, list) and len(choices) >= 2 and all(choice.get("next") in nodes for choice in choices if isinstance(choice, dict))
            checks.append({"assert": f"{node_id} branches to valid nodes", "status": "pass" if valid else "fail"})

    reachable: set[str] = set()
    pending = [start] if start in nodes else []
    while pending:
        node_id = pending.pop()
        if node_id in reachable:
            continue
        reachable.add(node_id)
        for choice in (nodes.get(node_id, {}).get("choices") or []):
            if isinstance(choice, dict) and choice.get("next") in nodes:
                pending.append(choice["next"])
    unreachable_endings = [node_id for node_id in endings if node_id not in reachable]
    checks.append({"assert": "all endings reachable", "status": "pass" if not unreachable_endings else "fail", "unreachable": unreachable_endings})
    ok = all(item["status"] == "pass" for item in checks)
    report = {
        "schema": "vibefilming.interactive_drama_playtest.v1",
        "status": "passed" if ok else "failed",
        "checks": checks,
    }
    _write_json(project_dir / "drama_playtest_report.json", report)
    return report


def write_game_canvas(project_dir: Path, manifest: dict[str, Any]) -> tuple[Path, Path]:
    project_id = manifest["project_id"]
    phases = manifest.get("phases", {})
    game = manifest.get("interactive_game", {})
    story_only = game.get("template_id") == "branching_cinema_v1" and not game.get("framework_entry")
    if story_only:
        generation_column = ("agent", "剧本生成", "生成树状分支剧本", phases.get("game_story", {}).get("status", "pending"))
        test_column = ("test", "剧本测试", "结构校验 + 运行时校验", phases.get("drama_playtest", {}).get("status", "pending"))
        assets_subtitle = "story-only 阶段跳过"
    else:
        generation_column = ("agent", "Codex Agent", "生成 game_framework", phases.get("game_framework", {}).get("status", "pending"))
        test_column = ("test", "玩法测试", "结构测试 + 交互入口检查", phases.get("game_playtest", {}).get("status", "pending"))
        assets_subtitle = "等待用户确认后开始"
    columns = [
        ("prompt", "用户输入", manifest.get("brief", ""), "done"),
        ("template", "玩法模板", game.get("template_id", ""), phases.get("game_template", {}).get("status", "pending")),
        generation_column,
        test_column,
        ("canvas", "游戏画布", "框架产物和素材队列", phases.get("game_canvas", {}).get("status", "pending")),
        ("assets", "素材生成", assets_subtitle, phases.get("game_assets", {}).get("status", "pending")),
    ]
    graph = {
        "schema": "vibefilming.game_canvas.v1",
        "project_id": project_id,
        "columns": [
            {"id": cid, "title": title, "subtitle": subtitle, "status": status}
            for cid, title, subtitle, status in columns
        ],
        "edges": [[columns[i][0], columns[i + 1][0]] for i in range(len(columns) - 1)],
        "framework_entry": game.get("framework_entry", ""),
    }
    graph_path = project_dir / "game_canvas.json"
    html_path = project_dir / "game_canvas.html"
    _write_json(graph_path, graph)
    cards = "\n".join(
        f'<article class="card {escape(item["status"])}"><span>{escape(item["status"])}</span><h2>{escape(item["title"])}</h2><p>{escape(item["subtitle"])}</p></article>'
        for item in graph["columns"]
    )
    html_path.write_text(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{escape(project_id)} Game Canvas</title>
<style>body{{margin:0;background:#07090b;color:#f3ead8;font-family:ui-sans-serif,system-ui,sans-serif}}main{{padding:28px}}.top{{margin-bottom:20px}}h1{{margin:0;font-size:30px}}.grid{{display:grid;grid-template-columns:repeat(6,260px);gap:18px;align-items:start;overflow:auto;padding-bottom:30px}}.card{{min-height:210px;border:1px solid #2a3440;border-radius:22px;background:linear-gradient(145deg,#171b20,#101316);padding:18px;box-shadow:0 24px 70px #0008}}.card span{{display:inline-block;border-radius:999px;padding:5px 8px;background:#3d4652;color:#c8d1dc;font-size:12px}}.card.done span,.card.passed span{{background:#1f7a4d}}.card.running span,.card.in_progress span{{background:#2f62aa}}.card.pending span{{background:#9a7424}}.card.failed span{{background:#9b3630}}h2{{margin:18px 0 8px}}p{{color:#b8ad9c;line-height:1.55}}</style></head>
<body><main><section class="top"><p>VIBEFILMING GAME WORKFLOW CANVAS</p><h1>{escape(project_id)}</h1></section><section class="grid">{cards}</section></main></body></html>""", encoding="utf-8")
    return graph_path, html_path


def create_plain_game_project(
    brief: str,
    project_id: str | None = None,
    template_id: str = "branching_cinema_v1",
) -> dict[str, Any]:
    """Create a playable interactive project without generating images or videos."""
    if template_id not in interactive_runtime.GAME_TEMPLATES:
        raise ValueError(f"unknown template_id: {template_id}")

    if project_id:
        project_dir = ws.project_path(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "project_id": project_id,
            "project_dir": str(project_dir),
            "brief": brief,
            "created_at": ws._now_str(),
            "phases": {},
            "budget": {"max_seedance_calls": 0, "seedance_used": 0, "max_vlm_calls": 0, "vlm_used": 0},
            "entities": {},
        }
        ws.write_manifest(project_id, manifest)
    else:
        manifest = ws.project_create(brief, max_seedance_calls=0)
        project_id = manifest["project_id"]
        project_dir = Path(manifest["project_dir"])

    for subdir in ("game", "game/assets", "game/nodes"):
        (project_dir / subdir).mkdir(parents=True, exist_ok=True)

    template = _json_clone(interactive_runtime.GAME_TEMPLATES[template_id])
    story_graph = build_story_graph_from_brief(brief, template_id=template_id)
    drama_bible = build_drama_bible_from_brief(brief, story_graph)
    asset_manifest = build_placeholder_asset_manifest(story_graph)

    template_path = project_dir / "game_template.json"
    bible_path = project_dir / "drama_bible.json"
    story_path = project_dir / "story_graph.json"
    assets_path = project_dir / "asset_manifest.json"
    _write_json(template_path, template)
    _write_json(bible_path, drama_bible)
    _write_json(story_path, story_graph)
    _write_json(assets_path, asset_manifest)

    drama_spec = build_agent_spec(
        brief,
        _json_clone(GAME_DESIGN_TEMPLATES["branching_cinema"]),
        project_dir,
    )
    drama_report = test_interactive_drama(project_dir, drama_spec)
    runtime_issues = [
        *interactive_runtime._validate_story_graph(story_graph, template),
        *interactive_runtime._validate_asset_manifest(asset_manifest, story_graph, template),
    ]
    runtime_report = {
        "schema": "vibefilming.runtime_story_validation.v1",
        "status": "passed" if not runtime_issues else "failed",
        "issues": runtime_issues,
    }
    runtime_report_path = project_dir / "runtime_story_validation.json"
    _write_json(runtime_report_path, runtime_report)

    manifest = ws.read_manifest(project_id)
    manifest.setdefault("phases", {}).update({
        "game_template": {"status": "done", "path": str(template_path)},
        "game_story": {"status": "done", "path": str(story_path)},
        "drama_playtest": {
            "status": "done" if drama_report["status"] == "passed" else "failed",
            "path": str(project_dir / "drama_playtest_report.json"),
        },
        "runtime_story_validation": {
            "status": "done" if runtime_report["status"] == "passed" else "failed",
            "path": str(runtime_report_path),
        },
        "game_framework": {"status": "ready", "runtime": "film.interactive_runtime"},
        "game_assets": {"status": "skipped", "path": str(assets_path)},
    })
    manifest["interactive_game"] = {
        "template_id": template_id,
        "template_path": str(template_path),
        "drama_bible_path": str(bible_path),
        "story_graph_path": str(story_path),
        "asset_manifest_path": str(assets_path),
        "asset_generation": "skipped",
        "framework_entry": "",
    }

    if drama_report["status"] != "passed" or runtime_report["status"] != "passed":
        ws.write_manifest(project_id, manifest)
        raise RuntimeError(
            "interactive drama validation failed; see drama_playtest_report.json "
            "and runtime_story_validation.json"
        )

    canvas_graph_path = project_dir / "game_canvas.json"
    canvas_path = project_dir / "game_canvas.html"
    manifest["phases"]["game_canvas"] = {
        "status": "done",
        "path": str(canvas_path),
        "graph_path": str(canvas_graph_path),
    }
    manifest["interactive_game"].update({
        "canvas_path": str(canvas_path),
        "canvas_graph_path": str(canvas_graph_path),
    })
    write_game_canvas(project_dir, manifest)
    ws.write_manifest(project_id, manifest)

    return {
        "project_id": project_id,
        "project_dir": str(project_dir),
        "template_id": template_id,
        "template_path": str(template_path),
        "drama_bible_path": str(bible_path),
        "story_graph_path": str(story_path),
        "asset_manifest_path": str(assets_path),
        "runtime_validation_path": str(runtime_report_path),
        "canvas_path": str(canvas_path),
        "canvas_graph_path": str(canvas_graph_path),
        "test_status": drama_report["status"],
        "node_count": len(story_graph["nodes"]),
    }


def create_agent_game_project(
    brief: str,
    project_id: str | None = None,
    template_id: str | None = None,
    progress_callback: Any | None = None,
) -> dict[str, Any]:
    """Create a game project by asking a Codex SDK agent to build the framework first."""
    def report(stage: str, message: str, status: str = "running") -> None:
        if progress_callback:
            progress_callback(stage, message, status)

    report("project", "正在创建互动短剧项目")
    if project_id:
        project_dir = ws.project_path(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("logs", "game_framework", "assets", "game"):
            (project_dir / sub).mkdir(parents=True, exist_ok=True)
        manifest = {
            "project_id": project_id,
            "project_dir": str(project_dir),
            "brief": brief,
            "created_at": ws._now_str(),
            "phases": {},
            "budget": {"max_seedance_calls": 0, "seedance_used": 0, "max_vlm_calls": 0, "vlm_used": 0},
            "entities": {},
        }
        ws.write_manifest(project_id, manifest)
    else:
        manifest = ws.project_create(brief, max_seedance_calls=0)
        project_id = manifest["project_id"]
        project_dir = Path(manifest["project_dir"])
        for sub in ("game_framework", "assets", "game"):
            (project_dir / sub).mkdir(parents=True, exist_ok=True)

    game_template = choose_game_template(brief, template_id)
    spec = build_agent_spec(brief, game_template, project_dir)
    report("project", "项目目录与生成合同已创建", "done")
    report("template", f"已锁定玩法模板：{game_template['name']}", "done")
    story_graph = build_story_graph_from_brief(brief, template_id="branching_cinema_v1")
    asset_manifest = build_placeholder_asset_manifest(story_graph)
    asset_manifest["status"] = "pending"
    for item in asset_manifest["nodes"].values():
        item["status"] = "pending"
        item["notes"] = "玩法框架测试完成后，等待用户确认开始素材生成。"

    template_path = project_dir / "game_design_template.json"
    spec_path = project_dir / "agent_spec.json"
    story_path = project_dir / "story_graph.json"
    assets_path = project_dir / "asset_manifest.json"
    _write_json(template_path, game_template)
    _write_json(spec_path, spec)
    _write_json(story_path, story_graph)
    _write_json(assets_path, asset_manifest)

    manifest = ws.read_manifest(project_id)
    manifest.setdefault("phases", {}).update({
        "game_template": {"status": "done", "path": str(template_path)},
        "game_agent_spec": {"status": "done", "path": str(spec_path)},
        "game_framework": {"status": "running", "path": str(project_dir / "game_framework")},
        "game_playtest": {"status": "pending"},
        "game_canvas": {"status": "pending"},
        "game_assets": {"status": "pending", "path": str(assets_path)},
    })
    manifest["interactive_game"] = {
        "template_id": game_template["template_id"],
        "template_path": str(template_path),
        "agent_spec_path": str(spec_path),
        "story_graph_path": str(story_path),
        "asset_manifest_path": str(assets_path),
        "framework_dir": str(project_dir / "game_framework"),
        "framework_entry": str(project_dir / "game_framework" / "index.html"),
        "asset_generation": "pending",
    }
    ws.write_manifest(project_id, manifest)

    try:
        report("codex", "Codex 正在生成短剧圣经、剧情图谱与可玩框架")
        agent_result = run_game_framework_agent(project_dir, spec_path, brief, game_template)
        _write_json(project_dir / "logs" / "game_framework_agent.json", agent_result)
        report("codex", "Codex 已完成剧情与可玩框架", "done")
    except Exception as exc:
        agent_result = {"mode": "codex_sdk", "status": "failed", "error": str(exc)}
        _write_json(project_dir / "logs" / "game_framework_agent.json", agent_result)
        manifest = ws.read_manifest(project_id)
        manifest["phases"]["game_framework"] = {
            "status": "failed",
            "path": str(project_dir / "game_framework"),
            "error": str(exc),
        }
        manifest["phases"]["game_playtest"] = {"status": "blocked", "reason": "Codex agent failed"}
        manifest["phases"]["game_assets"] = {"status": "blocked", "reason": "Framework must pass first"}
        ws.write_manifest(project_id, manifest)
        graph_path, canvas_path = write_game_canvas(project_dir, manifest)
        report("codex", "Codex 生成失败，已保留日志与失败画布", "failed")
        raise RuntimeError(
            f"Codex SDK 未能生成游戏框架。项目已保留在 {project_dir}，"
            f"请查看 logs/game_framework_agent.json。原始错误：{exc}"
        ) from exc

    manifest = ws.read_manifest(project_id)
    manifest["phases"]["game_framework"] = {
        "status": "done",
        "path": str(project_dir / "game_framework"),
        "runner": agent_result.get("mode", "unknown"),
    }
    ws.write_manifest(project_id, manifest)

    report("playtest", "正在执行框架与剧情合同测试")
    test_report = test_game_framework(project_dir, spec)
    drama_report: dict[str, Any] | None = None
    if game_template["template_id"] == "branching_cinema":
        drama_report = test_interactive_drama(project_dir, spec)
        try:
            story_graph = json.loads(story_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Codex 未写出有效的 story_graph.json：{exc}") from exc
        runtime_issues = interactive_runtime._validate_story_graph(
            story_graph,
            interactive_runtime.BRANCHING_CINEMA_TEMPLATE,
        )
        if runtime_issues:
            _write_json(project_dir / "runtime_story_validation.json", {
                "schema": "vibefilming.runtime_story_validation.v1",
                "status": "failed",
                "issues": runtime_issues,
            })
            manifest = ws.read_manifest(project_id)
            manifest["phases"]["game_playtest"] = {
                "status": "failed",
                "path": str(project_dir / "game_playtest_report.json"),
                "error": "Runtime story contract failed",
            }
            manifest["phases"]["runtime_story_validation"] = {
                "status": "failed",
                "path": str(project_dir / "runtime_story_validation.json"),
                "issues": runtime_issues,
            }
            manifest["phases"]["game_assets"] = {
                "status": "blocked",
                "reason": "Runtime story contract must pass before asset generation",
            }
            manifest["interactive_game"]["asset_generation"] = "blocked"
            ws.write_manifest(project_id, manifest)
            manifest = ws.read_manifest(project_id)
            graph_path, canvas_path = write_game_canvas(project_dir, manifest)
            manifest["phases"]["game_canvas"] = {"status": "done", "path": str(canvas_path)}
            manifest["interactive_game"]["canvas_path"] = str(canvas_path)
            manifest["interactive_game"]["canvas_graph_path"] = str(graph_path)
            ws.write_manifest(project_id, manifest)
            report("playtest", "剧情未通过运行时合同校验，素材阶段已阻止", "failed")
            raise RuntimeError(
                "剧情图谱不满足 runtime 合同："
                + "; ".join(runtime_issues)
            )
        _write_json(project_dir / "runtime_story_validation.json", {
            "schema": "vibefilming.runtime_story_validation.v1",
            "status": "passed",
            "issues": [],
        })
        asset_manifest = build_placeholder_asset_manifest(story_graph)
        asset_manifest["status"] = "pending"
        for item in asset_manifest["nodes"].values():
            item["status"] = "pending"
            item["notes"] = "互动短剧剧情与玩法已通过前置测试，等待用户确认开始素材生成。"
        _write_json(assets_path, asset_manifest)

    manifest = ws.read_manifest(project_id)
    combined_pass = test_report["status"] == "passed" and (
        drama_report is None or drama_report["status"] == "passed"
    )
    manifest["phases"]["game_playtest"] = {
        "status": "done" if combined_pass else "failed",
        "path": str(project_dir / "game_playtest_report.json"),
    }
    if drama_report is not None:
        manifest["phases"]["drama_playtest"] = {
            "status": "done" if drama_report["status"] == "passed" else "failed",
            "path": str(project_dir / "drama_playtest_report.json"),
        }
        manifest["interactive_game"]["drama_bible_path"] = str(project_dir / "drama_bible.json")
        manifest["phases"]["runtime_story_validation"] = {
            "status": "done",
            "path": str(project_dir / "runtime_story_validation.json"),
        }
    if not combined_pass:
        manifest["phases"]["game_assets"] = {"status": "blocked", "reason": "Playtest failed"}
    ws.write_manifest(project_id, manifest)

    manifest = ws.read_manifest(project_id)
    graph_path, canvas_path = write_game_canvas(project_dir, manifest)
    manifest["phases"]["game_canvas"] = {"status": "done", "path": str(canvas_path)}
    manifest["interactive_game"]["canvas_path"] = str(canvas_path)
    manifest["interactive_game"]["canvas_graph_path"] = str(graph_path)
    manifest["interactive_game"]["playtest_report_path"] = str(project_dir / "game_playtest_report.json")
    ws.write_manifest(project_id, manifest)

    if not combined_pass:
        report("playtest", "测试失败，素材阶段已阻止", "failed")
        raise RuntimeError(
            f"Codex 已生成产物但测试失败。项目保留在 {project_dir}，"
            "请先修复 game_playtest_report.json 或 drama_playtest_report.json 中的失败项。"
        )

    report("playtest", "框架、剧情与运行时合同测试通过", "done")
    report("canvas", "正在生成工作流画布")
    report("canvas", "工作流画布已生成", "done")
    report("assets", "素材生成等待确认", "pending")
    return {
        "project_id": project_id,
        "project_dir": str(project_dir),
        "template_id": game_template["template_id"],
        "template_path": str(template_path),
        "agent_spec_path": str(spec_path),
        "framework_dir": str(project_dir / "game_framework"),
        "framework_entry": str(project_dir / "game_framework" / "index.html"),
        "playtest_report_path": str(project_dir / "game_playtest_report.json"),
        "canvas_path": str(canvas_path),
        "story_graph_path": str(story_path),
        "asset_manifest_path": str(assets_path),
        "asset_generation": "pending",
        "agent_mode": agent_result.get("mode", "unknown"),
        "test_status": "passed" if combined_pass else "failed",
        "node_count": len(story_graph["nodes"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a Codex-agent generated interactive game project.")
    parser.add_argument("--brief", required=True, help="Game premise or user prompt.")
    parser.add_argument("--project-id", help="Optional explicit project id.")
    parser.add_argument("--template-id", default="", help="tower_defense / card_battle / branching_cinema. Empty = auto.")
    parser.add_argument("--legacy-plain", action="store_true", help="Use the old deterministic story-only generator.")
    parser.add_argument("--serve", action="store_true", help="Start the Web runtime after creating files.")
    parser.add_argument("--open", action="store_true", help="Open the runtime in the default browser.")
    parser.add_argument("--port", type=int, default=interactive_runtime.DEFAULT_PORT)
    args = parser.parse_args(argv)

    if args.legacy_plain:
        result = create_plain_game_project(args.brief, args.project_id, "branching_cinema_v1")
    else:
        result = create_agent_game_project(args.brief, args.project_id, args.template_id or None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(
        "Open framework:\n"
        f"{result.get('framework_entry')}\n"
        "Open canvas:\n"
        f"{result.get('canvas_path')}"
    )

    if args.serve or args.open:
        runtime = interactive_runtime.start_interactive_runtime_server(
            result["story_graph_path"],
            None,
            result["asset_manifest_path"],
            port=args.port,
        )
        if not runtime:
            print("Interactive runtime failed to start.")
            return 1
        print(f"Interactive runtime: {runtime['url']}")
        if args.open:
            webbrowser.open(runtime["url"])
        try:
            while True:
                threading.Event().wait(3600)
        except KeyboardInterrupt:
            return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
