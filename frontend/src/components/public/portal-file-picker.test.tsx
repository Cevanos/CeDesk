import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { PortalFilePicker, addFiles, extensionOf } from "@/components/public/portal-file-picker";
import type { PortalFileLimits } from "@/lib/api/types";

const limits: PortalFileLimits = {
  enabled: true,
  max_files: 2,
  max_file_bytes: 100,
  max_total_bytes: 150,
  blocked_extensions: ["exe", "js"],
};
const file = (name: string, size = 10) => new File([new Uint8Array(size)], name);

describe("extensionOf", () => {
  it("uses the text after the last dot, lower case", () => {
    expect(extensionOf("a.tar.GZ")).toBe("gz");
    expect(extensionOf("README")).toBe("");
  });
});

describe("addFiles", () => {
  it("accepts good files", () => {
    expect(addFiles([], [file("a.png"), file("README")], limits)).toEqual({
      files: [expect.any(File), expect.any(File)],
      problems: [],
    });
  });
  it("refuses blocked (any case), empty, big, too many and over-total files", () => {
    const r = addFiles([], [file("x.EXE"), file("e.txt", 0), file("big.txt", 101)], limits);
    expect(r.files).toHaveLength(0);
    expect(r.problems).toHaveLength(3);
    const t = addFiles([file("a", 100)], [file("b", 60)], limits);
    expect(t.problems[0]).toMatch(/in total/);
    const n = addFiles([file("a"), file("b")], [file("c")], limits);
    expect(n.problems[0]).toMatch(/up to 2 files/);
  });
});

function Harness({ limits: l = limits }: { limits?: PortalFileLimits | null }) {
  const [files, setFiles] = useState<File[]>([]);
  return (
    <PortalFilePicker limits={l} files={files} onChange={setFiles}>
      <textarea aria-label="msg" />
    </PortalFilePicker>
  );
}

describe("PortalFilePicker", () => {
  it("shows only the children when files are off", () => {
    render(<Harness limits={null} />);
    expect(screen.queryByText(/Attach files/)).toBeNull();
    expect(screen.getByLabelText("msg")).toBeInTheDocument();
  });

  it("shows the hint, adds a file from the picker and removes it", async () => {
    const user = userEvent.setup();
    const { container } = render(<Harness />);
    expect(screen.getByText(/Up to 2 files, 100 B each/)).toBeInTheDocument();
    await user.upload(container.querySelector("input[type=file]")!, file("a.png"));
    expect(screen.getByText("a.png")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove a.png" }));
    expect(screen.queryByText("a.png")).toBeNull();
  });

  it("adds dropped and pasted files", () => {
    render(<Harness />);
    const box = screen.getByLabelText("msg");
    fireEvent.drop(box, { dataTransfer: { files: [file("d.pdf")], types: ["Files"] } });
    expect(screen.getByText("d.pdf")).toBeInTheDocument();
    fireEvent.paste(box, { clipboardData: { files: [file("p.png")] } });
    expect(screen.getByText("p.png")).toBeInTheDocument();
  });

  it("explains a refused file in a live region", () => {
    render(<Harness />);
    fireEvent.drop(screen.getByLabelText("msg"), {
      dataTransfer: { files: [file("setup.exe")], types: ["Files"] },
    });
    expect(screen.getByRole("status")).toHaveTextContent(".exe files can't be attached");
  });
});
