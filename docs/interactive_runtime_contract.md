# 互动影游三层契约

互动影游不要把剧情、框架和素材混在一起。推荐流水线是：

1. **剧情设计层**：用户提示词 + 预置 `game_template.json` -> 生成 `story_graph.json`。
2. **框架开发层**：Codex 读取 `game_template.json` -> 开发可填充素材的 Web game framework。
3. **素材生成层**：VibeFilming 读取 `story_graph.json` -> 生成视频、封面、关键帧，并写入 `asset_manifest.json`。

最后 Web runtime 只做解释和合并：

```text
game_template.json + story_graph.json + asset_manifest.json
                    -> /api/runtime
                    -> playable_story
                    -> Web 展示
```

## 1. 剧情设计层

输入：

- 用户提示词
- 预置或已确认的 `game_template.json`

输出：

- `story_graph.json`
- `drama_bible.json`（互动短剧模板）

互动短剧默认由 Codex SDK agent 生成。Agent 必须产出至少 8 个剧情节点、3 个可达结局、角色/场景/视觉风格圣经，并让 Web 框架实际读取生成的 `story_graph.json`。

要求：

- 只写剧情节点、选择、条件、变量影响和素材需求。
- 不新增玩法变量。
- 不绑定最终视频路径。
- 每个节点要给 `asset_requirements`，供素材生成层使用。

示例：

```json
{
  "schema": "vibefilming.interactive_story.v1",
  "template_id": "branching_cinema_v1",
  "title": "雨夜来电",
  "logline": "一个导演在午夜接到陌生来电。",
  "start_node": "cold_open",
  "nodes": {
    "cold_open": {
      "title": "午夜剪辑室",
      "subtitle": "电话响起，监视器里出现一帧从未拍过的画面。",
      "duration": 9,
      "mood": "低频雨声 / 冷白屏幕 / 近景呼吸",
      "asset_requirements": {
        "scene": "雨夜剪辑室，冷白监视器光照亮主角侧脸。",
        "continuity_refs": ["director", "editing_room", "midnight_rain"]
      },
      "choices": [
        { "text": "接起电话", "next": "phone_call", "effects": { "trust": 1 } },
        { "text": "检查画面", "next": "hidden_frame", "effects": { "clue": 1 } }
      ]
    }
  }
}
```

## 2. 框架开发层

输入：

- `game_template.json`

输出：

- 可填充素材的 Web game framework

要求：

- Codex agent 生成真实可玩的 `game_framework/`，而非静态壳。
- 框架读取项目的 `story_graph.json` 后渲染实际生成的剧情和选择。
- 框架支持空素材状态：素材还没生成时用占位舞台，素材补齐后自动播放真实视频。
- Agent 必须同时提交 `playtest.mjs`；系统会检查文件合同、玩法系统、剧情可达性与 Node playtest。

当前轻量框架入口：

```bash
python3 -m film.interactive_runtime --open
```

接项目文件：

```bash
python3 -m film.interactive_runtime \
  --template projects/<project_id>/game_template.json \
  --graph projects/<project_id>/story_graph.json \
  --assets projects/<project_id>/asset_manifest.json \
  --open
```

## 3. 素材生成层

输入：

- `story_graph.json`
- `asset_requirements`
- 全局一致性设定

输出：

- `asset_manifest.json`

示例：

```json
{
  "schema": "vibefilming.asset_manifest.v1",
  "story_title": "雨夜来电",
  "status": "ready",
  "consistency_bible": {
    "visual_style": "雨夜悬疑短片，低饱和黑金色调。",
    "characters": {
      "director": "30岁左右剪辑师，深色外套，所有节点保持同一服装和发型。"
    },
    "locations": {
      "editing_room": "小型剪辑室，双显示器、外接硬盘、窗外雨夜。"
    }
  },
  "nodes": {
    "cold_open": {
      "status": "ready",
      "video": "nodes/cold_open.mp4",
      "poster": "nodes/cold_open.jpg",
      "keyframes": ["nodes/cold_open_kf01.jpg"]
    }
  }
}
```

## 素材一致性原则

素材生成层必须维护 `consistency_bible`：

- `characters`：角色外观、服装、发型、年龄、表演气质。
- `locations`：主要空间的平面关系、光源、道具和镜头方向。
- `visual_style`：色调、镜头质感、颗粒、构图倾向。

每个节点的 `asset_requirements.continuity_refs` 必须引用这些基准。生成视频时优先复用角色参考图、场景参考图和关键帧，不能让每个节点独立抽卡。

## API

- `GET /api/templates`：内置模板列表
- `GET /api/template`：当前模板
- `GET /api/story`：剧情设计产物
- `GET /api/assets`：素材生成产物
- `GET /api/runtime`：合并后的运行包
- `GET /media/<path>`：读取素材文件

`/api/runtime` 返回：

```json
{
  "schema": "vibefilming.interactive_runtime_package.v1",
  "template": {},
  "story": {},
  "assets": {},
  "playable_story": {}
}
```

其中 `playable_story` 是运行时临时合成结果：它把 `asset_manifest.nodes.*.video` 填到对应剧情节点上，但不会改写原始 `story_graph.json`。
