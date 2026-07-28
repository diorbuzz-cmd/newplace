import unittest

from naver_place_news.local_ui_contract_check import evaluate_contract


class LocalUiContractCheckTests(unittest.TestCase):
    def test_evaluate_contract_reports_pass_when_dom_and_backend_contract_match(self):
        contract = {
            "required_dom_ids": ["place_url", "marketing-brief-json"],
            "forbidden_dom_ids": ["har_file"],
            "research_request_keys": ["url"],
            "research_response_keys": ["identity", "marketing_brief"],
            "runtime_har_upload_required": False,
        }
        health = {
            "research_data_source": "REGISTERED_HAR_API_TEMPLATE",
            "runtime_har_upload_required": False,
        }
        html = '<input id="place_url"><pre id="marketing-brief-json"></pre>'

        result = evaluate_contract(contract, health, html)

        self.assertTrue(result["ok"])
        self.assertEqual(result["failures"], [])

    def test_evaluate_contract_reports_mismatched_dom_and_runtime_mode(self):
        contract = {
            "required_dom_ids": ["place_url", "marketing-brief-json"],
            "forbidden_dom_ids": ["har_file"],
            "research_request_keys": ["url"],
            "research_response_keys": ["identity", "marketing_brief"],
            "runtime_har_upload_required": False,
        }
        health = {
            "research_data_source": "LOCAL_HAR_ONLY",
            "runtime_har_upload_required": True,
        }
        html = '<input id="har_file">'

        result = evaluate_contract(contract, health, html)

        self.assertFalse(result["ok"])
        self.assertIn('required DOM id missing: place_url', result["failures"])
        self.assertIn('required DOM id missing: marketing-brief-json', result["failures"])
        self.assertIn('forbidden DOM id present: har_file', result["failures"])
        self.assertIn('health research_data_source mismatch: LOCAL_HAR_ONLY', result["failures"])
        self.assertIn('health runtime_har_upload_required must be false', result["failures"])


if __name__ == "__main__":
    unittest.main()
