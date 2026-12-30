declare const module: { exports: unknown };

interface Window {
  showOpenFilePicker?(options: {
    multiple: boolean;
    types: { description: string; accept: Record<string, string[]> }[];
  }): Promise<FileSystemFileHandle[]>;
}
interface Navigator { connection?: { saveData?: boolean; effectiveType: string } }
