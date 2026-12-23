import { useRef, useState } from "react";
import { normalizeApiError, uploadDataset, uploadMultipleDatasets } from "../services/api";
import { DATASET_LIMITS } from "../utils/constants";
import { formatBytes, getFileExtension } from "../utils/formatters";
import { IconCheck, IconDataset, IconTrash, IconUpload } from "./Icons";
import Badge from "./ui/Badge";
import Button from "./ui/Button";
import ErrorBanner from "./ui/ErrorBanner";
import Modal from "./ui/Modal";

export default function DatasetUploadModal({ open, onClose, workspaceId, workspaceName, onUploaded }) {
    const fileInputRef = useRef(null);
    const [files, setFiles] = useState([]);
    const [sheetName, setSheetName] = useState("");
    const [dragging, setDragging] = useState(false);
    const [uploading, setUploading] = useState(false);
    const [progress, setProgress] = useState(0);
    const [phase, setPhase] = useState(""); // "" | "uploading" | "processing" | "done"
    const [error, setError] = useState(null);
    const [successResult, setSuccessResult] = useState(null);

    const resetState = () => {
        setFiles([]);
        setSheetName("");
        setDragging(false);
        setUploading(false);
        setProgress(0);
        setPhase("");
        setError(null);
        setSuccessResult(null);
    };

    const handleClose = () => {
        if (uploading) return;
        resetState();
        onClose?.();
    };

    const validateAndAddFiles = (incomingList) => {
        setError(null);
        setSuccessResult(null);
        const incoming = Array.from(incomingList || []);
        if (!incoming.length) return;

        for (const f of incoming) {
            const ext = getFileExtension(f.name);
            if (!DATASET_LIMITS.allowedExtensions.includes(ext)) {
                setError({
                    title: "Unsupported File Format",
                    message: `"${f.name}" is not supported. Upload ${DATASET_LIMITS.allowedExtensions.join(", ")} files only.`,
                });
                return;
            }
            if (f.size === 0) {
                setError({
                    title: "Empty File",
                    message: `"${f.name}" appears to be empty (0 bytes).`,
                });
                return;
            }
            if (f.size > DATASET_LIMITS.maxUploadBytes) {
                setError({
                    title: "File Too Large",
                    message: `"${f.name}" is ${formatBytes(f.size)}, which exceeds the ${DATASET_LIMITS.maxUploadMB} MB backend upload limit.`,
                });
                return;
            }
        }

        setFiles((prev) => {
            const existingKeys = new Set(prev.map((x) => `${x.name}:${x.size}`));
            const unique = incoming.filter((f) => !existingKeys.has(`${f.name}:${f.size}`));
            return [...prev, ...unique];
        });
    };

    const removeFile = (idx) => {
        setFiles((prev) => prev.filter((_, i) => i !== idx));
    };

    const isExcelSingle =
        files.length === 1 && [".xlsx", ".xls"].includes(getFileExtension(files[0].name));

    const handleUpload = async () => {
        if (!files.length) {
            setError({ title: "No File Selected", message: "Select one or more CSV, XLSX, or XLS files to upload." });
            return;
        }

        setUploading(true);
        setError(null);
        setProgress(0);
        setPhase("uploading");

        const onUploadProgress = (evt) => {
            if (evt.total) {
                const pct = Math.round((evt.loaded / evt.total) * 100);
                setProgress(pct);
                if (pct >= 100) setPhase("processing");
            }
        };

        try {
            let res;
            if (files.length === 1) {
                res = await uploadDataset(files[0], {
                    workspaceId,
                    sheetName: isExcelSingle && sheetName.trim() ? sheetName.trim() : undefined,
                    onUploadProgress,
                });
            } else {
                res = await uploadMultipleDatasets(files, {
                    workspaceId,
                    onUploadProgress,
                });
            }

            if (!res?.success) {
                throw new Error(res?.detail || res?.message || "Upload did not succeed.");
            }

            setProgress(100);
            setPhase("done");
            setSuccessResult(res);
            await onUploaded?.(res);
        } catch (err) {
            setError(normalizeApiError(err, "Dataset upload failed."));
            setPhase("");
        } finally {
            setUploading(false);
        }
    };

    return (
        <Modal
            open={open}
            onClose={handleClose}
            title="Upload Dataset"
            size="lg"
            footer={
                successResult ? (
                    <>
                        <Button variant="secondary" onClick={resetState}>
                            Upload Another
                        </Button>
                        <Button variant="primary" onClick={handleClose}>
                            Done
                        </Button>
                    </>
                ) : (
                    <>
                        <Button variant="secondary" onClick={handleClose} disabled={uploading}>
                            Cancel
                        </Button>
                        <Button variant="primary" onClick={handleUpload} disabled={uploading || files.length === 0}>
                            <IconUpload size={15} />
                            {uploading
                                ? (phase === "processing" ? "Processing…" : `Uploading ${progress}%…`)
                                : files.length > 1
                                    ? `Upload ${files.length} Datasets`
                                    : "Upload Dataset"}
                        </Button>
                    </>
                )
            }
        >
            <div className="stack-4">
                <div className="flex-between flex-wrap text-sm">
                    <span className="text-muted">
                        Target workspace: <strong style={{ color: "var(--color-text)" }}>{workspaceName || workspaceId}</strong>
                    </span>
                    <div className="flex-row flex-wrap">
                        <Badge tone="neutral">CSV · XLSX · XLS</Badge>
                        <Badge tone="neutral">Max {DATASET_LIMITS.maxUploadMB} MB</Badge>
                        <Badge tone="neutral">Max {DATASET_LIMITS.maxRows.toLocaleString()} rows</Badge>
                    </div>
                </div>

                {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

                {successResult ? (
                    <div className="alert alert-success" role="status">
                        <IconCheck size={18} style={{ flexShrink: 0, marginTop: 2 }} />
                        <div className="alert-body">
                            <div className="alert-title">{successResult.message || "Upload complete"}</div>
                            {Array.isArray(successResult.uploaded_datasets) ? (
                                <ul style={{ margin: "6px 0 0", paddingLeft: "1.1rem" }}>
                                    {successResult.uploaded_datasets.map((d) => (
                                        <li key={d.dataset_id}>
                                            <strong>{d.filename}</strong> → table <code>{d.table_name}</code> ({d.rows.toLocaleString()} rows, {d.columns} cols)
                                        </li>
                                    ))}
                                </ul>
                            ) : (
                                <p style={{ marginTop: 4 }}>
                                    <strong>{successResult.filename}</strong> imported as table{" "}
                                    <code>{successResult.table_name}</code> (
                                    {successResult.dataset?.rows?.toLocaleString()} rows,{" "}
                                    {successResult.dataset?.columns} columns).
                                </p>
                            )}
                        </div>
                    </div>
                ) : (
                    <>
                        <div
                            className={`dropzone ${dragging ? "dragging" : ""}`}
                            role="button"
                            tabIndex={0}
                            aria-label="Drop CSV or Excel files here, or press Enter to browse"
                            onClick={() => fileInputRef.current?.click()}
                            onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                    e.preventDefault();
                                    fileInputRef.current?.click();
                                }
                            }}
                            onDragOver={(e) => {
                                e.preventDefault();
                                setDragging(true);
                            }}
                            onDragLeave={() => setDragging(false)}
                            onDrop={(e) => {
                                e.preventDefault();
                                setDragging(false);
                                validateAndAddFiles(e.dataTransfer?.files);
                            }}
                        >
                            <input
                                ref={fileInputRef}
                                type="file"
                                accept=".csv,.xlsx,.xls"
                                multiple
                                className="sr-only"
                                onChange={(e) => {
                                    validateAndAddFiles(e.target.files);
                                    e.target.value = "";
                                }}
                                disabled={uploading}
                            />
                            <div className="empty-state-icon" style={{ margin: "0 auto 12px" }}>
                                <IconUpload size={22} />
                            </div>
                            <p className="font-semibold">Drop CSV or Excel files here, or click to browse</p>
                            <p className="text-xs text-muted" style={{ marginTop: 4 }}>
                                Supports single or multi-file uploads into separate tables (max {DATASET_LIMITS.maxColumns} columns, {DATASET_LIMITS.maxSheets} Excel sheets).
                            </p>
                        </div>

                        {files.length > 0 && (
                            <div className="card card-compact stack-2">
                                <div className="text-xs font-semibold text-subtle" style={{ textTransform: "uppercase", letterSpacing: "0.04em" }}>
                                    Selected Files ({files.length})
                                </div>
                                {files.map((f, idx) => (
                                    <div key={`${f.name}-${idx}`} className="list-row">
                                        <div className="flex-row" style={{ minWidth: 0 }}>
                                            <IconDataset size={16} style={{ color: "var(--color-primary-600)", flexShrink: 0 }} />
                                            <div style={{ minWidth: 0 }}>
                                                <div className="text-sm font-medium truncate">{f.name}</div>
                                                <div className="text-xs text-subtle">
                                                    {formatBytes(f.size)} · {getFileExtension(f.name).toUpperCase().replace(".", "")}
                                                </div>
                                            </div>
                                        </div>
                                        <Button
                                            size="sm"
                                            variant="ghost"
                                            onClick={() => removeFile(idx)}
                                            disabled={uploading}
                                            aria-label={`Remove ${f.name}`}
                                        >
                                            <IconTrash size={14} />
                                        </Button>
                                    </div>
                                ))}
                            </div>
                        )}

                        {isExcelSingle && (
                            <div className="form-field">
                                <label htmlFor="upload-sheet-name" className="form-label">
                                    Excel Sheet Name <span className="text-subtle font-medium">(optional)</span>
                                </label>
                                <input
                                    id="upload-sheet-name"
                                    type="text"
                                    className="input"
                                    placeholder="Leave blank to import the first sheet"
                                    value={sheetName}
                                    onChange={(e) => setSheetName(e.target.value)}
                                    disabled={uploading}
                                />
                                <span className="form-hint">
                                    Backend forwards <code>sheet_name</code> directly to <code>POST /upload</code>.
                                </span>
                            </div>
                        )}

                        {uploading && (
                            <div className="stack-2" role="status" aria-live="polite">
                                <div className="flex-between text-xs text-muted">
                                    <span>
                                        {phase === "processing"
                                            ? "Validating schema, normalizing columns, and storing in SQLite…"
                                            : `Uploading to backend… ${progress}%`}
                                    </span>
                                    <span>{phase === "processing" ? "Processing" : `${progress}%`}</span>
                                </div>
                                <div className="progress-track">
                                    <div
                                        className={`progress-bar ${phase === "processing" ? "indeterminate" : ""}`.trim()}
                                        style={phase === "processing" ? undefined : { width: `${progress}%` }}
                                    />
                                </div>
                            </div>
                        )}
                    </>
                )}
            </div>
        </Modal>
    );
}
