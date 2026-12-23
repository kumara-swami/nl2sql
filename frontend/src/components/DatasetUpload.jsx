import { useState } from "react";
import { uploadDataset } from "../services/api";

function DatasetUpload({ onUploadSuccess, workspaceId }) {

    const [file, setFile] = useState(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState("");

    const handleFileChange = (event) => {

        const selectedFile = event.target.files[0];

        setError("");

        if (!selectedFile) {
            setFile(null);
            return;
        }

        setFile(selectedFile);
    };

    const handleUpload = async () => {

        if (!file) {
            setError("Please select a CSV or Excel file.");
            return;
        }

        try {

            setLoading(true);
            setError("");

            const data = await uploadDataset(
                file,
                workspaceId ? { workspaceId } : undefined
            );

            if (!data.success) {
                throw new Error(
                    data.detail ||
                    data.message ||
                    "Dataset upload failed."
                );
            }

            onUploadSuccess(data);

        } catch (error) {

            setError(
                error.response?.data?.detail ||
                error.message ||
                "Dataset upload failed."
            );

        } finally {

            setLoading(false);
        }
    };

    return (
        <section className="card">

            <h2>Upload Dataset</h2>

            <p>
                Upload a CSV or Excel dataset to begin.
            </p>

            <input
                type="file"
                accept=".csv,.xlsx,.xls"
                onChange={handleFileChange}
            />

            {file && (
                <p>
                    Selected: <strong>{file.name}</strong>
                </p>
            )}

            <button
                onClick={handleUpload}
                disabled={loading}
            >
                {loading
                    ? "Processing..."
                    : "Upload Dataset"}
            </button>

            {error && (
                <p className="error">
                    {error}
                </p>
            )}

        </section>
    );
}

export default DatasetUpload;