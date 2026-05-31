import requests
from requests.auth import HTTPBasicAuth
import json

CABRELLA_API_KEY = "51F68CA5CD383E2133819465ABE1A"
CABRELLA_API_SECRET = "B79A316B839CDB6F6ECAD77A39EB4"

BASE_URL = "https://devapi.cabrella.com"


def get_cabrella_token():
    url = "https://devapi.cabrella.com/api/v1.0/token/ApiToken"
    response = requests.get(url, auth=HTTPBasicAuth(CABRELLA_API_KEY, CABRELLA_API_SECRET))
    # print('Cabrella token response:', response.text or '[No response body]')  # Debug print
    response.raise_for_status()
    token = response.json().get("access_token")
    # print('Cabrella token value:', token)  # Debug print
    return token

def get_label_rates(payload):
    url = f"{BASE_URL}/api/v1.0/labels/rate"
    headers = {
        'Authorization': f'Bearer {get_cabrella_token()}',
        'Content-Type': 'application/json'
    }
    response = requests.post(url, json=payload, headers=headers)
    try:
        response.raise_for_status()
    except requests.HTTPError:
        raise
    return response.json()

def purchase_label(shipment_id, rate_id):
    url = f"{BASE_URL}/api/v1.0/labels/purchase"
    headers = {
        'Authorization': f'Bearer {get_cabrella_token()}',
        'Content-Type': 'application/json'
    }
    payload = {
        "shipmentId": shipment_id,
        "rateId": rate_id
    }
    response = requests.post(url, json=payload, headers=headers)
    response.raise_for_status()
    return response.json()

def get_tracking_data(transaction_id):
    """
    Get tracking data for a shipment using transaction ID
    
    Args:
        transaction_id (str): The transaction ID from the shipping label
        
    Returns:
        dict: Tracking information from Cabrella API
    """
    url = f"{BASE_URL}/api/v1.0/labels/{transaction_id}/tracking"
    headers = {
        'Authorization': f'Bearer {get_cabrella_token()}',
        'Content-Type': 'application/json'
    }
    
    try:
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        return response.json()
    except requests.HTTPError as e:
        print(f"HTTP Error getting tracking data: {e}")
        return {"error": f"HTTP Error: {e}"}
    except Exception as e:
        print(f"Error getting tracking data: {e}")
        return {"error": f"Error: {e}"}
