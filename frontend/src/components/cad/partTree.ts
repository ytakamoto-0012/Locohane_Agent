/**
 * 3D ビューアの左のパネルの構成ツリー（STEP/IGES のアセンブリ）とレイヤーの一覧（DXF）の組み立て。
 * サーフェース 1 枚・カーブ・点だけの「部品」（element。src/cad/export_mesh.py の _is_element）は行に出さない。
 * three.js・React は使わない（frontend/tests/partTree.test.ts で Node から動かす）。
 */
import type { CadItemInfo } from './cadData';

export interface TreeNode {
  key: string;
  name: string;
  /** 空なら葉（部品か、要素だけを持つ組立）。 */
  children: TreeNode[];
  /** 部品の行のときだけ。 */
  part?: CadItemInfo;
  /** この行の表示／非表示が効く部品の ID（行に出さない要素も含む）。 */
  ids: number[];
}

/** 部品の path（"組立/サブ組立/部品"）からツリーを作る。同じ名前の部品（同じ部品の別の配置）も別の葉にする。 */
export function buildTree(parts: CadItemInfo[], flat: boolean): TreeNode[] {
  const root: TreeNode = { key: 'root', name: '', children: [], ids: [] };
  for (const part of parts) {
    const names = flat ? [part.name ?? `#${part.id}`] : (part.path ?? part.name ?? `#${part.id}`).split('/');
    let node = root;
    names.slice(0, -1).forEach((name, depth) => {
      let child = node.children.find((c) => !c.part && c.name === name);
      if (!child) {
        child = { key: `${node.key}/${depth}:${name}`, name, children: [], ids: [] };
        node.children.push(child);
      }
      child.ids.push(part.id);
      node = child;
    });
    if (part.element) continue;
    node.children.push({ key: `p${part.id}`, name: names[names.length - 1] || `#${part.id}`, children: [], part, ids: [part.id] });
  }
  // アセンブリでない（操作する部品が 1 つ以下の）モデルではツリーを出さない。DXF のレイヤーは 1 つでも出す。
  return flat || leafCount(root) > 1 ? collapse(root).children : [];
}

/** 要素だけの組立が並ぶだけの組立は、一番上の 1 行にまとめる（要素の入れ物を並べても操作の役に立たないため）。 */
function collapse(node: TreeNode): TreeNode {
  return hasPart(node) || node.key === 'root' ? { ...node, children: node.children.map(collapse) } : { ...node, children: [] };
}

function hasPart(node: TreeNode): boolean {
  return !!node.part || node.children.some(hasPart);
}

/** まとめた後の葉の数。 */
function leafCount(node: TreeNode): number {
  if (node.key !== 'root' && (node.part || !hasPart(node))) return 1;
  return node.children.reduce((n, c) => n + leafCount(c), 0);
}
