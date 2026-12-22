import { describe, expect, it } from "vitest";
import {
  ARTIFACT_ADOPT_ALREADY_COPY,
  ARTIFACT_ADOPT_CONFLICT_COPY,
  ARTIFACT_ADOPT_SUCCESS_COPY,
  ARTIFACT_ADOPT_VERSION_CHANGED_COPY,
  artifactAdoptCommandId,
  artifactAdoptNotice,
  buildAdoptArtifactCommand,
  classifyArtifactAdoptFailure,
} from "./assistantSyncArtifact";

describe("adopt_artifact 命令构造（2.3/4.3）", () => {
  it("单条命令、稳定 command id、携带期望目标版本", () => {
    const command = buildAdoptArtifactCommand({
      artifactId: "art-1",
      targetVersion: "3",
    });
    expect(command.command_type).toBe("adopt_artifact");
    expect(command.payload).toEqual({
      artifact_id: "art-1",
      expected_target_version: "3",
    });
    expect(command.command_id).toMatch(/^art_adopt_/);
    expect(command.command_id).toBe(artifactAdoptCommandId("art-1", "3"));
    expect(command.command_id).toBe(
      buildAdoptArtifactCommand({ artifactId: "art-1", targetVersion: 3 })
        .command_id,
    );
    expect(
      buildAdoptArtifactCommand({ artifactId: "art-1", targetVersion: "4" })
        .command_id,
    ).not.toBe(command.command_id);
  });

  it("没有 targetVersion 时不发送 expected_target_version", () => {
    const command = buildAdoptArtifactCommand({ artifactId: "art-2" });
    expect(command.payload).toEqual({ artifact_id: "art-2" });
    expect(command.command_id).toBe(
      artifactAdoptCommandId("art-2", undefined),
    );
    expect(
      buildAdoptArtifactCommand({ artifactId: "art-2", targetVersion: null })
        .command_id,
    ).toBe(command.command_id);
  });

  it("回执按服务端 version_changed 给版本提示；冲突码分类不把 409 当成功", () => {
    expect(artifactAdoptNotice({ version_changed: true })).toBe(
      ARTIFACT_ADOPT_VERSION_CHANGED_COPY,
    );
    expect(artifactAdoptNotice({ version_changed: false })).toBe(
      ARTIFACT_ADOPT_SUCCESS_COPY,
    );
    expect(
      classifyArtifactAdoptFailure({
        status: 409,
        code: "artifact_already_adopted",
      }),
    ).toBe("already_adopted");
    expect(
      classifyArtifactAdoptFailure({ status: 409, code: "artifact_not_adoptable" }),
    ).toBe("not_adoptable");
    expect(
      classifyArtifactAdoptFailure({ status: 404, code: "artifact_not_found" }),
    ).toBe("not_found");
    expect(classifyArtifactAdoptFailure({ status: 409 })).toBe("conflict");
    expect(
      classifyArtifactAdoptFailure({
        status: 409,
        code: "artifact_target_changed",
      }),
    ).toBe("target_changed");
    expect(
      classifyArtifactAdoptFailure({
        status: 409,
        code: "artifact_hook_missing",
      }),
    ).toBe("target_changed");
    expect(classifyArtifactAdoptFailure(new Error("network"))).toBe("other");
    expect(ARTIFACT_ADOPT_ALREADY_COPY).toContain("已经采纳过了");
    expect(ARTIFACT_ADOPT_CONFLICT_COPY).toContain("刷新");
  });

  it("简介候选下标随命令发送，并参与 command id 的幂等键", () => {
    const picked = buildAdoptArtifactCommand({
      artifactId: "art-intro",
      targetVersion: "1",
      choiceIndex: 1,
    });
    expect(picked.payload).toEqual({
      artifact_id: "art-intro",
      expected_target_version: "1",
      choice_index: 1,
    });
    expect(picked.command_id).not.toBe(
      buildAdoptArtifactCommand({
        artifactId: "art-intro",
        targetVersion: "1",
        choiceIndex: 0,
      }).command_id,
    );
    expect(picked.command_id).toBe(
      artifactAdoptCommandId("art-intro", "1", 1),
    );
  });

  it("伏笔多选下标随命令发送，并参与 command id 的幂等键", () => {
    const picked = buildAdoptArtifactCommand({
      artifactId: "art-hooks",
      targetVersion: "0",
      choiceIndices: [0, 2],
    });
    expect(picked.payload).toEqual({
      artifact_id: "art-hooks",
      expected_target_version: "0",
      choice_indices: [0, 2],
    });
    expect(picked.command_id).not.toBe(
      buildAdoptArtifactCommand({
        artifactId: "art-hooks",
        targetVersion: "0",
        choiceIndices: [0],
      }).command_id,
    );
  });
});
