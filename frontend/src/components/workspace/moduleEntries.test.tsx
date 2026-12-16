/**
 * 验证恢复后的「模块库」导航、「作品模块」侧栏与「对话写作 | 场景推演」模式共存。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import ConversationPanel from "./ConversationPanel";
import AppHeader from "./AppHeader";
import WritingNavigator from "../writing/WritingNavigator";
import WritingLayout from "./WritingLayout";
import WorkspaceModulePaper from "./WorkspaceModulePaper";
import { useModuleLibraryStore } from "../../state/moduleLibrary";
import { useWorkspaceModulesStore } from "../../state/workspaceModules";
import { useWorkspaceStore } from "../../state/workspace";

vi.mock("../../state/navigation", async importOriginal => ({
  ...await importOriginal<typeof import("../../state/navigation")>(),
  useWorkspacePage: () => ({ kind: "writing", workspaceId: "ws_1", chapterId: "ch1" }),
}));

describe("模块入口恢复与写作模式共存", () => {
  const savedWorkspaceInit = { ...useWorkspaceStore.getInitialState() };
  const savedLibraryInit = { ...useModuleLibraryStore.getInitialState() };
  const savedModulesInit = { ...useWorkspaceModulesStore.getInitialState() };

  beforeEach(() => {
    const wsPatch = {
      currentId: "ws_1",
      bindings: [
        {
          id: "ws_1",
          name: "雪见馆测试作品",
          path: "C:/tmp/book",
          exists: true,
        },
      ],
      ready: true,
      loading: false,
      file: null,
    };
    Object.assign(useWorkspaceStore.getInitialState(), wsPatch);
    useWorkspaceStore.setState(wsPatch);

    const libPatch = {
      workspaceId: "ws_1",
      assembly: {
        schema_version: 1,
        library_id: "lib_1",
        digest: "dig_1",
        bindings: [
          {
            id: "bnd_1",
            label: "暴雪山庄人物",
            module: {
              library_id: "lib_1",
              module_id: "mod_0001",
              revision_id: "rev_0001",
            },
            kind: "characters" as const,
            name: "暴雪山庄人物",
            deleted: false,
            problems: [],
          },
        ],
        links: [],
      },
    };
    Object.assign(useModuleLibraryStore.getInitialState(), libPatch);
    useModuleLibraryStore.setState(libPatch);

    Object.assign(useWorkspaceModulesStore.getInitialState(), { selected: null });
    useWorkspaceModulesStore.setState({ selected: null });
  });

  afterEach(() => {
    Object.assign(useWorkspaceStore.getInitialState(), savedWorkspaceInit);
    useWorkspaceStore.setState(savedWorkspaceInit);
    Object.assign(useModuleLibraryStore.getInitialState(), savedLibraryInit);
    useModuleLibraryStore.setState(savedLibraryInit);
    Object.assign(useWorkspaceModulesStore.getInitialState(), savedModulesInit);
    useWorkspaceModulesStore.setState(savedModulesInit);
  });

  it("AppHeader 展示「模块库」导航链接", () => {
    const html = renderToStaticMarkup(
      <AppHeader
        page={{ kind: "writing", workspaceId: "ws_1" }}
        onOpen={() => undefined}
        onSelect={() => undefined}
      />,
    );
    expect(html).toContain("写作");
    expect(html).toContain("模块库");
    expect(html).toContain("#/library?workspace=ws_1");
  });

  it("WritingNavigator 展示「作品模块」与「让模型补充资料」按钮及已装入模块", () => {
    const html = renderToStaticMarkup(
      <WritingNavigator
        book={{
          structure_exists: true,
          chapters: [],
        }}
        selectedChapterId={null}
        selectedProsePath={null}
        loading={false}
        onStructure={() => undefined}
        onChapter={() => undefined}
        onProse={() => undefined}
        onAskModules={() => undefined}
        onAskStructure={() => undefined}
        planRevision="plan_1"
      />,
    );
    expect(html).toContain("写作约定");
    expect(html).toContain("修订记忆");
    expect(html).toContain("作品模块");
    expect(html).toContain("让模型补充资料");
    expect(html).toContain("暴雪山庄人物");
  });

  it("写作页对话栏只保留对话和修订记忆入口", () => {
    const html = renderToStaticMarkup(<ConversationPanel />);
    expect(html).toContain("chat-input");
    expect(html).toContain("修订记忆");
    expect(html).not.toContain("本章修订");
    expect(html).not.toContain("写作约定");
    expect(html).not.toContain("修改正文");
    expect(html).not.toContain("写作工作区");
  });

  it("WritingLayout 不再展示顶栏独立场景推演开关，保留作品模块侧栏", () => {
    const html = renderToStaticMarkup(<WritingLayout onOpen={() => undefined} />);
    expect(html).not.toContain("场景推演");
    expect(html).toContain("作品模块");
    expect(html).toContain("暴雪山庄人物");
  });

  it("WorkspaceModulePaper 保持纯只读展示", () => {
    const charHtml = renderToStaticMarkup(
      <WorkspaceModulePaper
        workspaceId="ws_1"
        binding={{
          id: "bnd_1",
          label: "暴雪山庄人物",
          module: { library_id: "lib_1", module_id: "mod_0001", revision_id: "rev_0001" },
          kind: "characters",
          name: "暴雪山庄人物",
          deleted: false,
          problems: [],
        }}
      />,
    );
    expect(charHtml).toContain("暴雪山庄人物");
  });
});
