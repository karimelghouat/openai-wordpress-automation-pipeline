import os
import yaml
import threading
import time
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from core.logger import logger

class GoogleSheetsManager:
    def __init__(self, spreadsheet_id, sheet_name="Sheet1"):
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name
        self.scopes = ['https://www.googleapis.com/auth/spreadsheets']
        self.creds = None
        self.service = None
        self.lock = threading.Lock()
        self._authenticate()

    def _authenticate(self):
        # Load service account path from settings.yaml or default
        settings_path = "config/settings.yaml"
        service_account_file = "config/service_account.json"
        
        if os.path.exists(settings_path):
            try:
                with open(settings_path, 'r', encoding='utf-8') as f:
                    settings = yaml.safe_load(f)
                    if settings and "google" in settings and "service_account_file" in settings["google"]:
                        service_account_file = settings["google"]["service_account_file"]
            except Exception as e:
                logger.warning(f"Failed to load settings.yaml, using default service account path. Error: {e}")

        if not os.path.exists(service_account_file):
            logger.error(f"Service account file not found at {service_account_file}")
            raise FileNotFoundError(f"Service account file not found at {service_account_file}")

        try:
            self.creds = Credentials.from_service_account_file(service_account_file, scopes=self.scopes)
            self.service = build('sheets', 'v4', credentials=self.creds)
            logger.info(f"Successfully authenticated with Google Sheets API for sheet: {self.sheet_name}")
        except Exception as e:
            logger.error(f"Failed to authenticate with Google Sheets API: {e}")
            raise

    def _col_idx_to_letter(self, idx):
        """Converts a 0-based column index to an Excel-style column letter (e.g., 0 -> A, 9 -> J)."""
        idx += 1
        col_letter = ""
        while idx > 0:
            idx, remainder = divmod(idx - 1, 26)
            col_letter = chr(65 + remainder) + col_letter
        return col_letter

    def _initialize_headers(self):
        """Fetches headers and initializes column mappings."""
        if self.service is None:
            self._authenticate()
            
        range_name = f"'{self.sheet_name}'"
        
        with self.lock:
            sheet = self.service.spreadsheets()
            result = sheet.values().get(spreadsheetId=self.spreadsheet_id, range=range_name).execute()
        
        values = result.get('values', [])

        if not values or len(values) < 2:
            logger.warning(f"No data found in {range_name} or missing headers.")
            return None, []

        # Row 2 (index 1) has headers
        headers = values[1]
        headers = [h.strip() for h in headers]
        headers_lower = [h.lower() for h in headers]
        
        # --- 1. Dynamically find the index of 'Status' ---
        try:
            status_idx = headers_lower.index("status")
            self.status_col_letter = self._col_idx_to_letter(status_idx)
            self.status_idx = status_idx
            logger.info(f"Dynamically found 'Status' at index {status_idx} (Column {self.status_col_letter})")
        except ValueError:
            logger.error("Could not find required column 'Status' in the header row.")
            return None, []

        # --- 2. Dynamically find other required indexes ---
        # NOTE: These names MUST match the actual column headers in the Google Sheet
        # and the keys used in main.py's row.get() calls.
        expected_columns = [
            "Source Title", "Source Link",
            "Source Image",
            "Featured and Recipe Card Image",
            "FAQs Image",
            "Status",
            # Canva 5x Text Columns + Legacy
            "Text 1", "Text 2", "Text 3", "Text 4", "Text 5", "Text",
            # Pinterest 5x Title Columns + Legacy
            "Title 1", "Title 2", "Title 3", "Title 4", "Title 5", "Title",
            # Pinterest 5x Media URL Columns + Legacy
            "Media URL 1", "Media URL 2", "Media URL 3", "Media URL 4", "Media URL 5", "Media URL",
            # Pinterest 5x Description Columns + Legacy
            "Description 1", "Description 2", "Description 3", "Description 4", "Description 5", "Description",
            # Other Pinterest / Metadata Columns
            "Pinterest board", "Board",
            "Thumbnail",
            "Link",
            "Publish date",
            "Keywords",
            "Prompt"
        ]
        
        self.col_mappings = {}
        for expected_col in expected_columns:
            try:
                col_idx = headers_lower.index(expected_col.lower())
                col_letter = self._col_idx_to_letter(col_idx)
                self.col_mappings[expected_col] = col_letter
            except ValueError:
                logger.debug(f"Missing expected column '{expected_col}' in the header row.")
        
        return headers, values[2:]

    def get_rows_by_status(self, target_status):
        """
        Fetches rows where 'Status' matches the target_status.
        Returns a list of dictionaries.
        """
        try:
            headers, data = self._initialize_headers()
            if not headers:
                return []

            target_rows = []
            status_idx = self.status_idx
            
            # Data starts at Row 3 (index 2)
            for i, row in enumerate(data, start=3):
                if len(row) > status_idx and row[status_idx].strip().lower() == target_status.lower():
                    row_data = {headers[j]: (row[j] if j < len(row) else "") for j in range(len(headers))}
                    row_data['_original_row'] = i
                    target_rows.append(row_data)
            
            return target_rows
            
        except Exception as e:
            logger.error(f"Error fetching rows by status '{target_status}' from Google Sheets: {e}")
            return []

    def get_ready_rows(self):
        """Fetches rows where 'Status' equals 'Ready'."""
        return self.get_rows_by_status('ready')

    def reclaim_stale_processing_rows(self):
        """
        Reverts any row still stuck at 'Processing' back to 'Ready'.
        A row is only ever left at 'Processing' if a previous run was killed
        (crash, OOM, power loss) between marking it 'Processing' and its own
        follow-up status update — there's no in-sheet timestamp to tell a
        genuinely-stale row apart from one another instance is actively
        working on, so this assumes single-instance-per-sheet operation and
        should be called once, up front, before a run starts claiming rows.
        Returns the number of rows reclaimed.
        """
        stuck_rows = self.get_rows_by_status('Processing')
        if not stuck_rows:
            return 0

        logger.warning(f"Found {len(stuck_rows)} row(s) stuck at 'Processing' (likely left over from an interrupted run) — reverting to 'Ready'.")
        updates = [
            {'row_index': row['_original_row'], 'data': {'Status': 'Ready'}}
            for row in stuck_rows
        ]
        self.batch_update_all_rows(updates)
        return len(stuck_rows)

    def get_empty_rows(self):
        """Fetches rows where 'Status' equals 'Empty' (unprocessed, awaiting scrape + prompts)."""
        return self.get_rows_by_status('empty')

    def _execute_with_retry(self, func, *args, **kwargs):
        """Executes a Google API call with exponential backoff retry logic (5 attempts)."""
        max_attempts = 5
        last_exception = None
        for attempt in range(1, max_attempts + 1):
            try:
                with self.lock:
                    return func(*args, **kwargs).execute()
            except Exception as e:
                last_exception = e
                # Exponential backoff: 2s, 4s, 8s, 16s, 32s...
                wait_time = 2 ** attempt
                logger.warning(f"Google API call failed (Attempt {attempt}/{max_attempts}). Retrying in {wait_time}s... Error: {e}")
                time.sleep(wait_time)
        
        logger.error(f"Google API call failed after {max_attempts} attempts: {last_exception}")
        return None

    def update_row_data(self, row_index, data_dict):
        """
        Updates multiple cells in a single row using a batch update.
        data_dict: { 'Column Name': 'New Value' }
        """
        if not self.service:
            logger.error("Google Sheets API service is not initialized.")
            return False

        if not data_dict:
            return True

        # Wrap it in a list to use the multi-row logic
        return self.batch_update_all_rows([{'row_index': row_index, 'data': data_dict}])

    def batch_update_all_rows(self, all_updates):
        """
        Updates multiple cells across multiple rows in a single request.
        all_updates: [
            {'row_index': 3, 'data': {'Media URL 1': '...', 'Status': 'Finalized'}},
            ...
        ]
        """
        if not self.service:
            logger.error("Google Sheets API service is not initialized.")
            return False

        if not all_updates:
            return True

        data_to_update = []
        for update in all_updates:
            row_idx = update.get('row_index')
            data_dict = update.get('data', {})
            
            for col_name, value in data_dict.items():
                if col_name == "Status":
                    # Handle status specially if needed, or use mapping
                    col_letter = getattr(self, 'status_col_letter', 'A') # Fallback to dynamic status col
                else:
                    col_letter = self.col_mappings.get(col_name)
                
                if col_letter:
                    range_name = f"'{self.sheet_name}'!{col_letter}{row_idx}"
                    data_to_update.append({
                        'range': range_name,
                        'values': [[value]]
                    })
                else:
                    logger.warning(f"Column '{col_name}' not found in mappings for row {row_idx}. Skipping.")

        if not data_to_update:
            return False

        try:
            body = {
                'valueInputOption': 'USER_ENTERED',
                'data': data_to_update
            }
            sheet = self.service.spreadsheets()
            
            result = self._execute_with_retry(
                sheet.values().batchUpdate,
                spreadsheetId=self.spreadsheet_id, body=body
            )
            
            if result:
                logger.info(f"Successfully compiled {len(data_to_update)} updates across multiple rows into 1 batch request.")
                return True
            return False
        except Exception as e:
            logger.error(f"Error in batch update across rows: {e}")
            return False

    def update_status(self, row_index, new_value):
        """
        Updates the target row's Status cell dynamically (e.g., Column J).
        row_index is 1-based index (e.g., 3 for row 3).
        """
        if not self.service:
            logger.error("Google Sheets API service is not initialized.")
            return False

        try:
            # Use the dynamically assessed letter, default to 'A' if unforeseen error
            col_letter = getattr(self, 'status_col_letter', 'A')
            range_name = f"'{self.sheet_name}'!{col_letter}{row_index}"
            
            body = {
                'values': [[new_value]]
            }
            sheet = self.service.spreadsheets()
            
            result = self._execute_with_retry(
                sheet.values().update,
                spreadsheetId=self.spreadsheet_id, range=range_name,
                valueInputOption='USER_ENTERED', body=body
            )
            
            if result:
                logger.info(f"Successfully updated status to '{new_value}' for row {row_index} in {self.sheet_name}.")
                return True
            return False
        except Exception as e:
            logger.error(f"Error updating status for row {row_index} in Google Sheets: {e}")
            return False

    def update_cell(self, row_index, col_name, new_value):
        """
        Updates a specific cell defined by its header name and row index.
        E.g. update_cell(3, 'Link', 'https://...')
        """
        if not self.service:
            logger.error("Google Sheets API service is not initialized.")
            return False

        col_letter = getattr(self, 'col_mappings', {}).get(col_name)
        if not col_letter:
            logger.error(f"Cannot update column '{col_name}' because it was not found in headers.")
            return False

        try:
            range_name = f"'{self.sheet_name}'!{col_letter}{row_index}"
            body = {'values': [[new_value]]}
            sheet = self.service.spreadsheets()
            
            result = self._execute_with_retry(
                sheet.values().update,
                spreadsheetId=self.spreadsheet_id, range=range_name,
                valueInputOption='USER_ENTERED', body=body
            )
            
            if result:
                logger.info(f"Successfully updated '{col_name}' to '{new_value}' for row {row_index} in {self.sheet_name}.")
                return True
            return False
        except Exception as e:
            logger.error(f"Error updating '{col_name}' for row {row_index} in Google Sheets: {e}")
            return False

    def replace_sheet_data(self, target_sheet_name, headers, data_rows):
        """
        Clears the target sheet and populates it with headers and data_rows.
        Creates the sheet if it does not exist.
        """
        if not self.service:
            logger.error("Google Sheets API service is not initialized.")
            return False

        try:
            sheet = self.service.spreadsheets()
            
            # 1. Check if sheet exists, if not create it
            sheet_metadata = self._execute_with_retry(sheet.get, spreadsheetId=self.spreadsheet_id)
            sheets = sheet_metadata.get('sheets', '')
            sheet_id = None
            for s in sheets:
                if s.get("properties", {}).get("title") == target_sheet_name:
                    sheet_id = s.get("properties", {}).get("sheetId")
                    break
            
            if sheet_id is None:
                # Create sheet
                body = {
                    "requests": [{
                        "addSheet": {
                            "properties": {
                                "title": target_sheet_name
                            }
                        }
                    }]
                }
                self._execute_with_retry(sheet.batchUpdate, spreadsheetId=self.spreadsheet_id, body=body)
                logger.info(f"Created new sheet '{target_sheet_name}'.")
            
            # 2. Clear the sheet
            self._execute_with_retry(
                sheet.values().clear,
                spreadsheetId=self.spreadsheet_id, range=f"'{target_sheet_name}'"
            )
            
            # 3. Write new data
            values = [headers] + data_rows
            body = {'values': values}
            self._execute_with_retry(
                sheet.values().update,
                spreadsheetId=self.spreadsheet_id, range=f"'{target_sheet_name}'!A1",
                valueInputOption='USER_ENTERED', body=body
            )
            
            logger.info(f"Successfully replaced data in sheet '{target_sheet_name}'.")
            return True
        except Exception as e:
            logger.error(f"Error replacing data in sheet '{target_sheet_name}': {e}")
            return False
