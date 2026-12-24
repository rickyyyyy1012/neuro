/** Orders and texts for the backups page. */
import { count, day, number, parseTime } from "./format";
import type { BackupChanges, BackupInfo, RestoreAction } from "./types";

export interface TreeFile {
  kind: "file";
  name: string;
  path: string;
  size: number;
}
export interface TreeFolder {
  kind: "folder";
  name: string;
  path: string;
  /** Of everything in it. */
  size: number;
  files: number;
  children: TreeNode[];
}
export type TreeNode = TreeFile | TreeFolder;

/** Folders first, then by name, as in the Explorer. */
export function fileTree(files: { path: string; size: number }[]): TreeNode[] {
  const root: TreeFolder = { kind: "folder", name: "", path: "", size: 0, files: 0, children: [] };
  for (const { path, size } of files) {
    const parts = path.split("/");
    const name = parts.pop()!;
    let folder = root;
    for (const part of parts) {
      const inside = folder.path ? `${folder.path}/${part}` : part;
      let next = folder.children.find((node): node is TreeFolder => node.kind === "folder" && node.path === inside);
      if (!next) {
        next = { kind: "folder", name: part, path: inside, size: 0, files: 0, children: [] };
        folder.children.push(next);
      }
      next.size += size;
      next.files += 1;
      folder = next;
    }
    folder.children.push({ kind: "file", name, path, size });
  }
  const sort = (nodes: TreeNode[]) => {
    nodes.sort((a, b) => Number(b.kind === "folder") - Number(a.kind === "folder") || a.name.localeCompare(b.name));
    for (const node of nodes) if (node.kind === "folder") sort(node.children);
  };
  sort(root.children);
  return root.children;
}

export function fileSize(bytes: number): string {
  if (bytes < 1000) return count(bytes, "byte");
  return bytes < 999_950 ? `${number(bytes / 1000)} KB` : `${number(bytes / 1_000_000)} MB`;
}

/** Backups of the same day together, in the order they come in. The day is that of this PC's clock, as the times shown are. */
export function byDay(backups: BackupInfo[], now: number): { title: string; backups: BackupInfo[] }[] {
  const days = new Map<string, BackupInfo[]>();
  for (const backup of backups) {
    const time = parseTime(backup.made_at);
    const title = time === null ? "Unknown day" : day(time) === day(now) ? "Today" : day(time);
    days.set(title, [...(days.get(title) ?? []), backup]);
  }
  return [...days].map(([title, backups]) => ({ title, backups }));
}

/** What happens to a file in a restore. */
export const ACTIONS: Record<RestoreAction, string> = {
  remove: "Removed",
  overwrite: "Overwritten",
  add: "Added",
  same: "Unchanged",
  keep: "Kept",
};

/** What a restore does to a chat, in words. */
export function chatChange({ action, lost, back }: Pick<BackupChanges["chats"][number], "action" | "lost" | "back">): string {
  if (action === "remove") return `The whole chat goes, with ${count(lost, "message")}`;
  if (action === "add") return `The chat comes back, with ${count(back, "message")}`;
  const parts = [lost && `loses ${count(lost, "message")}`, back && `gets ${count(back, "message")} back`].filter(Boolean);
  return parts.length ? parts.join(", ").replace(/^./, (letter) => letter.toUpperCase()) : "Only its title or details change";
}

export const changesNothing = ({ files }: Pick<BackupChanges, "files">) =>
  files.every(({ action }) => action === "same" || action === "keep");

export const restoreCommand = (name: string) => `python -m core.restore ${name}`;
