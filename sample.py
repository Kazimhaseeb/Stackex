sample_users = [
    {
        "first_name": "Mike", "last_name": "Brown", "email": "buyer@stackex.com",
        "phone": "123-456-7890", "role": "buyer", "active_role": "buyer", "password": "password123"
    },
    {
        "first_name": "Alice", "last_name": "Gold", "email": "alice@gold.com", 
        "phone": "111-111-1111", "role": "seller", "active_role": "seller", "password": "password123",
        "address": "123 Gold Street", "city": "New York", "stateCode": "NY", "postalCode": "10001", "countryCode": "US"
    },
    {
        "first_name": "Bob", "last_name": "Silver", "email": "bob@silver.com", 
        "phone": "222-222-2222", "role": "seller", "active_role": "seller", "password": "password123",
        "address": "456 Silver Avenue", "city": "Los Angeles", "stateCode": "CA", "postalCode": "90210", "countryCode": "US"
    },
    {
        "first_name": "Carol", "last_name": "Platinum", "email": "carol@platinum.com", 
        "phone": "333-333-3333", "role": "seller", "active_role": "seller", "password": "password123",
        "address": "789 Platinum Boulevard", "city": "Chicago", "stateCode": "IL", "postalCode": "60601", "countryCode": "US"
    },
    {
        "first_name": "Dave", "last_name": "Palladium", "email": "dave@palladium.com", 
        "phone": "444-444-4444", "role": "seller", "active_role": "seller", "password": "password123",
        "address": "321 Palladium Drive", "city": "Houston", "stateCode": "TX", "postalCode": "77001", "countryCode": "US"
    },
    {
        "first_name": "Eve", "last_name": "Metals", "email": "eve@metals.com", 
        "phone": "555-555-5555", "role": "seller", "active_role": "seller", "password": "password123",
        "address": "654 Metals Lane", "city": "Phoenix", "stateCode": "AZ", "postalCode": "85001", "countryCode": "US"
    },
    # Admin user
    {
        "first_name": "Admin", "last_name": "User", "email": "admin@stackex.com",
        "phone": "999-999-9999", "role": "admin", "active_role": "admin", "password": "password123"
    },
]

sample_listings = [
    {"name": "Gold Ring", "description": "Pure 24K gold ring", "weight": "20g", "length": 1.2, "width": 1.0, "height": 0.3, "price": 1200.00, "category": "gold", "seller_index": 1, "image": "gold_ring.png"},
    {"name": "Gold Necklace", "description": "Elegant gold necklace", "weight": "50g", "length": 18.0, "width": 0.5, "height": 0.2, "price": 3000.00, "category": "gold", "seller_index": 1, "image": "gold_necklace.png"},
    {"name": "Silver Coin", "description": "1oz Silver coin", "weight": "31.1g", "length": 1.5, "width": 1.5, "height": 0.1, "price": 45.00, "category": "silver", "seller_index": 2, "image": "silver_coin.png"},
    {"name": "Silver Bar", "description": "500g silver investment bar", "weight": "500g", "length": 5.0, "width": 2.5, "height": 0.5, "price": 350.00, "category": "silver", "seller_index": 2, "image": "silver_bar.png"},
    {"name": "Platinum Ring", "description": "Wedding ring in platinum", "weight": "15g", "length": 1.1, "width": 0.9, "height": 0.25, "price": 1500.00, "category": "platinum", "seller_index": 3, "image": "platinum_ring.png"},
    {"name": "Platinum Coin", "description": "Collector platinum coin", "weight": "30g", "length": 1.8, "width": 1.8, "height": 0.15, "price": 2500.00, "category": "platinum", "seller_index": 3, "image": "platinum_coin.png"},
    {"name": "Palladium Coin", "description": "Rare palladium coin", "weight": "10g", "length": 1.2, "width": 1.2, "height": 0.08, "price": 2000.00, "category": "palladium", "seller_index": 4, "image": "palladium_coin.png"},
    {"name": "Palladium Ring", "description": "Stylish palladium ring", "weight": "12g", "length": 1.0, "width": 0.8, "height": 0.2, "price": 1800.00, "category": "palladium", "seller_index": 4, "image": "palladium_ring.png"},
    {"name": "Mixed Metal Bar", "description": "Alloy of precious metals", "weight": "100g", "length": 3.0, "width": 1.5, "height": 0.3, "price": 500.00, "category": "gold", "seller_index": 5, "image": "mixed_metal_bar.png"},
    {"name": "Rare Element Coin", "description": "Special edition coin", "weight": "25g", "length": 1.6, "width": 1.6, "height": 0.12, "price": 850.00, "category": "silver", "seller_index": 5, "image": "rare_element_coin.png"},
]