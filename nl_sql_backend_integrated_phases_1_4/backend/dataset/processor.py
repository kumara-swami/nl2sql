import pandas as pd


def process_dataset(file_path: str, extension: str):
    """
    Read a CSV or Excel dataset and return
    the DataFrame and basic dataset information.
    """

    if extension == ".csv":
        dataframe = pd.read_csv(file_path)

    elif extension in {".xlsx", ".xls"}:
        dataframe = pd.read_excel(file_path)

    else:
        raise ValueError("Unsupported file format")

    information = {
        "rows": len(dataframe),
        "columns": len(dataframe.columns),
        "column_names": dataframe.columns.tolist(),
        "data_types": {
            column: str(dataframe[column].dtype)
            for column in dataframe.columns
        },
        "missing_values": {
            column: int(dataframe[column].isna().sum())
            for column in dataframe.columns
        }
    }

    return dataframe, information