/**
 * ファイルのドラッグ＆ドロップの共通の処理（チャットの入力欄 Composer.tsx と、3D ビューアの AI の入力欄 cad/CadAiPanel.tsx）。
 */

/** ドラッグしているものにファイルが含まれるか（文字列・リンクのドラッグには反応しない）。 */
export function dragHasFiles(dt: DataTransfer | null | undefined): boolean {
  return !!dt && Array.from(dt.types ?? []).includes('Files');
}

/**
 * ドロップされたファイル（フォルダは除く。フォルダはアップロードできず、ブラウザは中身の無い File として渡すため）。
 */
export function droppedFiles(dt: DataTransfer | null | undefined): File[] {
  if (!dt) return [];
  const items = Array.from(dt.items ?? []);
  if (items.length) {
    const files: File[] = [];
    for (const item of items) {
      if (item.kind !== 'file') continue;
      const entry = typeof item.webkitGetAsEntry === 'function' ? item.webkitGetAsEntry() : null;
      if (entry?.isDirectory) continue;
      const file = item.getAsFile();
      if (file) files.push(file);
    }
    return files;
  }
  return Array.from(dt.files ?? []);
}

/**
 * クリップボードの貼り付けに含まれる画像（スクリーンショット等）。ブラウザが付ける既定の名前（image.png）は
 * 続けて貼ると同じ名前になるので、clipboard-<時刻>-<番号>.<拡張子> に付け直す。
 */
export function pastedImageFiles(data: DataTransfer | null | undefined): File[] {
  return Array.from(data?.items ?? [])
    .filter((item) => item.kind === 'file' && item.type.startsWith('image/'))
    .map((item) => item.getAsFile())
    .filter((file): file is File => file !== null)
    .map((file, i) => {
      if (file.name && file.name !== 'image.png') return file;
      const ext = file.type.split('/')[1] ?? 'png';
      return new File([file], `clipboard-${Date.now()}-${i}.${ext}`, { type: file.type });
    });
}
