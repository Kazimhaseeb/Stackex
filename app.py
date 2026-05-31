from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from flask_wtf.csrf import CSRFProtect, generate_csrf
from functools import wraps
import secrets
import os
from flask import send_from_directory
from werkzeug.utils import secure_filename
from flask_migrate import Migrate
import stripe
from collections import defaultdict
from enum import Enum
from datetime import datetime, timedelta
from dotenv import load_dotenv, dotenv_values
from sample import sample_users, sample_listings
from models import db, User, Listing, Order, Review, Transaction, CartItem, OrderStatusHistory, Payment, ShippingAddress, BillingAddress, ListingImage, ShippingLabel, AdminShippingLabel
from cabrella import get_label_rates, purchase_label, get_tracking_data
from sqlalchemy.orm import scoped_session, sessionmaker
import re


# Initialize the app and configure
app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key'  # Change this
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app.config['SQLALCHEMY_DATABASE_URI'] = f"sqlite:///{os.path.join(BASE_DIR, 'users.db')}"
UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static/uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
csrf = CSRFProtect(app)
# db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'signin'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
migrate = Migrate(app, db) 
load_dotenv()


STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET")
stripe.api_key = os.getenv("stripe.api_key")
pub_stripe = os.getenv("pub_stripe")


@app.template_filter('datetimeformat')
def datetimeformat(value):
    return datetime.fromtimestamp(value).strftime('%Y-%m-%d %H:%M')


# Utility function for cart count
@app.context_processor
def utility_processor():
    def cart_count():
        if current_user.is_authenticated:
            return CartItem.query.filter_by(user_id=current_user.id).count()
        return 0
    return dict(cart_count=cart_count)


@app.context_processor
def inject_csrf_token():
    return dict(csrf_token=generate_csrf)

def seller_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.active_role != 'seller':
            if request.accept_mimetypes.best == 'application/json':
                return jsonify({'error': 'Seller access required'}), 403
            flash('Only sellers can access this feature', 'error')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function


class UserRole(Enum):
    BUYER = 'buyer'
    SELLER = 'seller'
    BOTH = 'both'


@app.route('/create-stripe-account', methods=['GET', 'POST']) 
@login_required
@seller_required
def create_stripe_account():
    if current_user.stripe_account_id:
        flash("You are already connected to Stripe.", "info")
        return redirect(url_for('dashboard'))

    try:
        # Create a Stripe Connected Account with prefilled business profile
        account = stripe.Account.create(
            type="express",
            country="US",
            email=current_user.email,
            business_type="individual",  # or "individual" if applicable
            business_profile={
                "name": "stackex",  # Replace with your desired company name
                "url": "https://stackex.com"  # Replace with your actual website
            },
            capabilities={
                "transfers": {"requested": True},
                "card_payments": {"requested": True}
            }
        )

        # Save account ID in the database
        current_user.stripe_account_id = account.id
        db.session.commit()

        # Generate Stripe onboarding link
        account_link = stripe.AccountLink.create(
            account=account.id,
            refresh_url=url_for('create_stripe_account', _external=True),
            return_url=url_for('dashboard', _external=True),
            type="account_onboarding"
        )

        return redirect(account_link.url)  # Redirect to Stripe onboarding

    except Exception as e:
        flash(f"Stripe error: {str(e)}", "error")
        return redirect(url_for('dashboard'))

    
@app.route('/webhook', methods=['POST'])
def stripe_webhook():
    payload = request.get_data(as_text=True)
    sig_header = request.headers.get('Stripe-Signature')

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, STRIPE_WEBHOOK_SECRET
        )

        if event['type'] == 'account.updated':
            account = event['data']['object']
            user = User.query.filter_by(stripe_account_id=account['id']).first()
            if user:
                print(f"Stripe account {account['id']} updated.")

        return jsonify(success=True)

    except stripe.error.SignatureVerificationError as e:
        return jsonify(success=False), 400
    
@app.route('/update-stripe-info')
@login_required
@seller_required
def update_stripe_info():
    if not current_user.stripe_account_id:
        flash("You must connect with Stripe first!", "error")
        return redirect(url_for('dashboard'))

    try:
        # Generate an account update link
        account_link = stripe.AccountLink.create(
            account=current_user.stripe_account_id,
            refresh_url=url_for('update_stripe_info', _external=True),
            return_url=url_for('dashboard', _external=True),
            type="account_onboarding"
        )
        return redirect(account_link.url)

    except Exception as e:
        flash(f"Stripe error: {str(e)}", "error")
        return redirect(url_for('dashboard'))


def set_payout_delay(seller_stripe_account_id, delay_days=7):
    """Modify seller's Stripe account to delay payouts."""
    try:
        stripe.Account.modify(
            seller_stripe_account_id,
            settings={
                "payouts": {
                    "schedule": {"interval": "daily", "delay_days": delay_days}
                }
            }
        )
        print(f"Payout delay of {delay_days} days set for {seller_stripe_account_id}")
    except Exception as e:
        print(f"Failed to set payout delay: {e}")


@app.route('/create-payment-intent', methods=['POST'])
@login_required
def create_payment_intent():
    payment_method_id = request.form.get("payment_method_id")
    if not payment_method_id:
        return jsonify({"success": False, "error": "Missing payment method"}), 400

    # Backend validation for required shipping and billing fields
    required_shipping = [
        'shipping_name', 'shipping_address', 'shipping_city', 'shipping_state_code',
        'shipping_postal_code', 'shipping_country_code', 'shipping_is_residential',
        'shipping_phone', 'shipping_email'
    ]
    required_billing = [
        'billing_full_name', 'billing_phone', 'billing_street', 'billing_city',
        'billing_state', 'billing_zip', 'billing_country'
    ]
    missing_shipping = [f for f in required_shipping if not request.form.get(f)]
    same_as_shipping = request.form.get('same_as_shipping') == 'on'
    missing_billing = []
    if not same_as_shipping:
        missing_billing = [f for f in required_billing if not request.form.get(f)]
    if missing_shipping:
        return jsonify({"success": False, "error": "Missing required shipping fields: " + ', '.join(missing_shipping)}), 400
    if missing_billing:
        return jsonify({"success": False, "error": "Missing required billing fields: " + ', '.join(missing_billing)}), 400

    cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
    if not cart_items:
        return jsonify({"success": False, "error": "Your cart is empty"}), 400

    try:
        # Step 1: Create or retrieve Stripe Customer
        if not current_user.stripe_customer_id:
            customer = stripe.Customer.create(
                email=current_user.email,
                name=f"{current_user.first_name} {current_user.last_name}"
            )
            current_user.stripe_customer_id = customer.id
            db.session.commit()
        else:
            customer = stripe.Customer.retrieve(current_user.stripe_customer_id)

        # Step 2: Attach payment method to customer
        stripe.PaymentMethod.attach(
            payment_method_id,
            customer=customer.id
        )

        # Step 3: Use shipping info from session if available
        shipping_breakdown = session.get('shipping_breakdown')
        total_shipping = session.get('total_shipping')
        if shipping_breakdown is None or total_shipping is None:
            # Fallback to recalculation if not present
            shipping_info = {
                'name': request.form.get('shipping_name'),
                'company_name': request.form.get('shipping_company_name'),
                'address': request.form.get('shipping_address'),
                'city': request.form.get('shipping_city'),
                'state_code': request.form.get('shipping_state_code'),
                'postal_code': request.form.get('shipping_postal_code'),
                'country_code': request.form.get('shipping_country_code'),
                'is_residential': request.form.get('shipping_is_residential') == 'true',
                'phone': request.form.get('shipping_phone'),
                'email': request.form.get('shipping_email')
            }
            total_shipping, shipping_breakdown = calculate_shipping_for_cart(cart_items, shipping_info)
        print(f"Total shipping: {total_shipping}")

        # Split cart items by seller
        from collections import defaultdict
        items_by_seller = defaultdict(list)
        for item in cart_items:
            items_by_seller[item.listing.seller_id].append(item)

        # Prepare response data
        payment_results = []

        # For each seller, calculate their actual shipping cost and create PaymentIntent
        validation_type = request.form.get("validation_type", "standard")
        per_item_validation_fee = 99.99 if validation_type == "premium" else 49.99

        for seller_id, items in items_by_seller.items():
            seller = User.query.get(seller_id)
            if not seller or not seller.stripe_account_id:
                continue

            set_payout_delay(seller.stripe_account_id, delay_days=7)

            # Calculate the total price for this seller's items
            seller_total_price = sum(item.listing.price * item.quantity for item in items)
            # Calculate the validation and insurance fee for this seller's items
            seller_validation_fee = sum(per_item_validation_fee * item.quantity for item in items)
            seller_insurance_fee = sum(item.listing.price * item.quantity * 0.02 for item in items)
            # Calculate actual shipping cost for this seller's items
            seller_shipping = sum(item_breakdown['total_shipping'] for item_breakdown in shipping_breakdown 
                                if any(item.listing_id == item_breakdown['listing_id'] for item in items))

            seller_total_amount = seller_total_price + seller_validation_fee + seller_insurance_fee + seller_shipping

            intent = stripe.PaymentIntent.create(
                amount=int(seller_total_amount * 100),
                currency="usd",
                customer=customer.id,
                payment_method=payment_method_id,
                confirm=True,
                off_session=True,
                payment_method_types=["card"],
                application_fee_amount=int((seller_validation_fee + seller_insurance_fee + seller_shipping) * 100),
                transfer_data={"destination": seller.stripe_account_id},
                metadata={
                    "user_id": current_user.id,
                    "seller_id": seller_id,
                    "shipping_breakdown": str(shipping_breakdown),
                    "validation_type": validation_type,
                    "seller_shipping": str(seller_shipping),
                    "seller_validation_fee": str(seller_validation_fee),
                    "seller_insurance_fee": str(seller_insurance_fee),
                    "seller_total_price": str(seller_total_price)
                }
            )
            payment_results.append({
                "seller_id": seller_id,
                "client_secret": intent.client_secret,
                "seller_total_amount": seller_total_amount
            })

        return jsonify({ "success": True, "payments": payment_results })

    except Exception as e:
        print("Stripe Exception:", str(e))
        return jsonify({ "success": False, "error": f"Stripe error: {str(e)}" }), 500


@app.route('/checkout')
@login_required
def checkout():
    data = session.get('checkout_data', {})
    client_secret = None
    final_total = 0

    try:
        cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
        final_total = sum(item.listing.price * item.quantity for item in cart_items)

        intent_id = session.get('payment_intent_id')
        if intent_id:
            intent = stripe.PaymentIntent.retrieve(intent_id)
            client_secret = intent.client_secret

    except Exception as e:
        print("❌ Error retrieving PaymentIntent:", str(e))

    return render_template(
        'checkout.html',
        data=data,
        final_total=final_total,
        client_secret=client_secret,
        stripe_publishable_key=pub_stripe
    )


@app.route('/payment_success')
@login_required
def payment_success():
    flash("✅ Your payment was successful!", "success")
    return redirect(url_for('orders'))


@app.route("/stripe_panel/<account_id>")
@login_required
@seller_required
def stripe_panel(account_id):
    try:
        # Get connected account info
        account = stripe.Account.retrieve(account_id)
        balance = stripe.Balance.retrieve(stripe_account=account_id)
        payouts = stripe.Payout.list(stripe_account=account_id)

        # Fetch upcoming orders for this seller (not completed/cancelled/cart)
        from models import Order, Transaction
        upcoming_orders = (
            Order.query
            .filter(
                Order.seller_id == current_user.id,
                Order.status.notin_(["completed", "cancelled", "cart"])
            )
            .order_by(Order.created_at.asc())
            .all()
        )

        # For each order, get product names (could be multiple per order)
        orders_data = []
        for order in upcoming_orders:
            product_names = [t.listing.name for t in order.transactions]
            orders_data.append({
                "id": order.id,
                "date": order.created_at,
                "products": product_names,
                "status": order.status
            })

        return render_template(
            "stripe_seller_dashboard.html",
            account=account,
            balance=balance,
            payouts=payouts,
            upcoming_orders=orders_data  # Pass to template
        )
    except stripe.error.StripeError as e:
        return f"Stripe Error: {e.user_message}", 500
    
    

@login_manager.user_loader
def load_user(id):
    # Updated SQLAlchemy 2.0 style
    return db.session.get(User, int(id))

def allowed_file(filename):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.template_filter('truncate_description')
def truncate_description(text):
    if not text:
        return ""
    return (text[:100] + '...') if len(text) > 50 else text


@app.route('/auth/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'GET':
        return render_template('signup.html')
    
    # POST request handling
    try:
        data = request.get_json() if request.is_json else request.form
        
        # Validate required fields
        if not all(field in data for field in ['first_name', 'email', 'phone', 'password']):
            flash('Please fill in all required fields.', 'error')
            return jsonify({'error': 'Missing required fields'}), 400

        # Check if user exists
        if User.query.filter_by(email=data['email']).first():
            flash('Email already registered.', 'error')
            return jsonify({'error': 'Email already registered'}), 409

        # Create new user
        user = User(
            first_name=data['first_name'],
            last_name=data.get('last_name', ''),
            email=data['email'],
            phone=data['phone'],
            role=data.get('role', 'buyer'),
            active_role=data.get('role', 'buyer')
        )
        user.set_password(data['password'])
        
        db.session.add(user)
        db.session.commit()
        
        login_user(user)
        flash('Account created successfully!', 'success')
        
        # For HTML form submissions, redirect to dashboard
        if not request.is_json:
            return redirect(url_for('dashboard'))
            
        # For API requests, return JSON
        return jsonify({
            'message': 'User registered successfully',
            'user': {
                'id': user.id,
                'email': user.email,
                'first_name': user.first_name
            }
        }), 201
        
    except Exception as e:
        db.session.rollback()
        flash('An error occurred. Please try again.', 'error')
        if request.is_json:
            return jsonify({'error': str(e)}), 500
        return redirect(url_for('signup'))
    

@app.route('/auth/signin', methods=['GET', 'POST'])
def signin():
    # Clear any existing flash messages at the start
    session.pop('_flashes', None)
    
    # GET request - show the signin form
    if request.method == 'GET':
        return render_template('signin.html')
    
    # POST request - handle the signin
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            login_user(user)
            flash('Welcome back!', 'success')
            # Redirect based on role
            if user.active_role == 'admin':
                return redirect(url_for('admin_dashboard'))
            return redirect(url_for('dashboard'))
        
        flash('Invalid email or password.', 'error')
        return redirect(url_for('signin'))
    
    return render_template('signin.html')

@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    if current_user.active_role != 'admin':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))
    # Redirect admin to the main dashboard
    return redirect(url_for('dashboard'))

@app.route('/auth/logout', methods=['POST'])
@login_required
def logout():
    logout_user()  # Use the imported logout_user function
    flash('Logged out successfully.', 'success')
    return redirect(url_for('index'))  # Redirect to home page after logout


@app.route('/auth/role/add/<role>', methods=['POST'])
@login_required
def add_role(role):
    if role in ['buyer', 'seller']:
        if current_user.role == 'buyer' and role == 'seller':
            current_user.role = 'both'
            current_user.active_role = 'seller'
        elif current_user.role == 'seller' and role == 'buyer':
            current_user.role = 'both'
            current_user.active_role = 'buyer'
        db.session.commit()
        flash(f'Successfully added {role} role', 'success')
    return redirect(url_for('dashboard'))

@app.route('/auth/role/switch/<role>', methods=['POST'])
@login_required
def switch_role(role):
    if role in ['buyer', 'seller'] and (current_user.role == role or current_user.role == 'both'):
        current_user.active_role = role
        db.session.commit()
        flash(f'Switched to {role} mode', 'success')
    return redirect(request.referrer or url_for('dashboard'))


@app.route('/auth/profile')
@login_required
def profile():
    # Render the profile page
    return render_template('profile_settings.html')

@app.route('/auth/profile', methods=['POST'])
@login_required
def update_profile():
    try:
        data = request.form
        
        # Update the user's information
        current_user.first_name = data.get('first_name')
        current_user.last_name = data.get('last_name')
        current_user.phone = data.get('phone')
        
        # Check if email is being changed and if it's available
        new_email = data.get('email')
        if new_email != current_user.email:
            existing_user = User.query.filter_by(email=new_email).first()
            if existing_user:
                flash('Email already in use.', 'error')
                return redirect(url_for('profile'))
            current_user.email = new_email

        db.session.commit()
        flash('Profile updated successfully!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash('An error occurred while updating your profile.', 'error')
        print(f"Error updating profile: {str(e)}")
    
    return redirect(url_for('profile'))

@app.route('/auth/change-password', methods=['POST'])
@login_required
def change_password():
    try:
        current_password = request.form.get('current_password')
        new_password = request.form.get('new_password')
        confirm_password = request.form.get('confirm_password')

        # Verify current password
        if not current_user.check_password(current_password):
            flash('Current password is incorrect.', 'error')
            return redirect(url_for('profile'))

        # Check if new passwords match
        if new_password != confirm_password:
            flash('New passwords do not match.', 'error')
            return redirect(url_for('profile'))

        # Update password
        current_user.set_password(new_password)
        db.session.commit()
        flash('Password changed successfully!', 'success')

    except Exception as e:
        db.session.rollback()
        flash('An error occurred while changing your password.', 'error')
        print(f"Error changing password: {str(e)}")

    return redirect(url_for('profile'))

@app.route('/auth/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'GET':
        return render_template('forgot_password.html')
        
    try:
        data = request.get_json() if request.is_json else request.form
        email = data.get('email')
        
        if not email:
            flash('Email required.', 'error')
            if request.is_json:
                return jsonify({'error': 'Email required'}), 400
            return redirect(url_for('forgot_password'))
            
        user = User.query.filter_by(email=email).first()
        
        if not user:
            flash('Email not found.', 'error')
            if request.is_json:
                return jsonify({'error': 'Email not found'}), 404
            return redirect(url_for('forgot_password'))
            
        # Generate reset token
        token = secrets.token_urlsafe(32)
        user.reset_token = token
        user.reset_token_expires = datetime.utcnow() + timedelta(hours=24)
        
        db.session.commit()
        
        # Here you would send the reset email with the token
        flash('Password reset instructions sent to your email.', 'success')
        
        if request.is_json:
            return jsonify({'message': 'Password reset instructions sent'}), 200
        return redirect(url_for('signin'))
        
    except Exception as e:
        db.session.rollback()
        print(f"Error in forgot_password: {str(e)}")  # Add this line
        import traceback
        traceback.print_exc()  # Add this line
        flash('An error occurred. Please try again.', 'error')
        if request.is_json:
            return jsonify({'error': str(e)}), 500
        return redirect(url_for('forgot_password'))

@app.route('/auth/reset-password/<token>', methods=['GET'])
def reset_password_page(token):
    user = User.query.filter_by(reset_token=token).first()
    
    if not user or not user.reset_token_expires or user.reset_token_expires < datetime.utcnow():
        flash('Invalid or expired reset token.', 'error')
        return redirect(url_for('signin'))
        
    return render_template('reset_password.html', token=token)

@app.route('/auth/reset-password', methods=['POST'])
def reset_password():
    try:
        data = request.get_json() if request.is_json else request.form
        token = data.get('token')
        password = data.get('password')
        password_confirm = data.get('password_confirm')
        
        if not token or not password:
            flash('Token and new password required.', 'error')
            if request.is_json:
                return jsonify({'error': 'Token and new password required'}), 400
            return redirect(url_for('reset_password_page', token=token))
            
        if not request.is_json and password != password_confirm:
            flash('Passwords do not match.', 'error')
            return redirect(url_for('reset_password_page', token=token))
            
        user = User.query.filter_by(reset_token=token).first()
        
        if not user or not user.reset_token_expires or user.reset_token_expires < datetime.utcnow():
            flash('Invalid or expired reset token.', 'error')
            if request.is_json:
                return jsonify({'error': 'Invalid or expired reset token'}), 400
            return redirect(url_for('signin'))
            
        user.set_password(password)
        user.reset_token = None
        user.reset_token_expires = None
        
        db.session.commit()
        flash('Password reset successfully!', 'success')
        
        if request.is_json:
            return jsonify({'message': 'Password reset successfully'}), 200
        return redirect(url_for('signin'))
        
    except Exception as e:
        db.session.rollback()
        flash('An error occurred. Please try again.', 'error')
        if request.is_json:
            return jsonify({'error': str(e)}), 500
        return redirect(url_for('reset_password_page', token=token))

@app.route('/')
def index():
    # Get recent active listings
    recent_listings = Listing.query.filter_by(status='active').order_by(Listing.created_at.desc()).limit(4).all()
    return render_template('index.html', listings=recent_listings)


@app.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html')


@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/upload-test', methods=['GET', 'POST'])
def upload_test():
    if request.method == 'POST':
        if 'images' not in request.files:
            flash('No file part', 'error')
            return redirect(request.url)
        files = request.files.getlist('images')
        for file in files:
            if file and allowed_file(file.filename):
                filename = secure_filename(file.filename)
                file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                file.save(file_path)
                print(f"Saved: {file_path}")
        flash('Files uploaded successfully!', 'success')
        return redirect(url_for('upload_test'))
    return render_template('upload_test.html')


@app.route('/listing/new', methods=['GET', 'POST'])
@login_required
@seller_required
def new_listing():
    if request.method == 'POST':
        try:
            # Retrieve form fields
            name = request.form.get('name')
            description = request.form.get('description', '')
            price = request.form.get('price')
            category = request.form.get('category', 'gold')
            weight_value = request.form.get('weight')
            weight_unit = request.form.get('weight_unit', 'ozt')

            # Validate required fields
            if not name or not price or not weight_value:
                flash('Product name, price and weight are required.', 'error')
                return redirect(url_for('new_listing'))

            # Validate and convert price and weight
            try:
                price_float = float(price)
                if price_float < 0:
                    raise ValueError
            except ValueError:
                flash('Please enter a valid price.', 'error')
                return redirect(url_for('new_listing'))

            try:
                weight_float = float(weight_value)
                if weight_float < 0:
                    raise ValueError
            except ValueError:
                flash('Please enter a valid weight.', 'error')
                return redirect(url_for('new_listing'))

            # Format the weight as desired (for example "1.234 ozt")
            formatted_weight = f"{weight_float:.3f} {weight_unit}"

            # Create the listing (flush to get an id)
            listing = Listing(
                name=name,
                description=description,
                weight=formatted_weight,
                price=price_float,
                category=category,
                seller_id=current_user.id,
                status='active'
            )
            db.session.add(listing)
            db.session.flush()  # ensures listing.id is set

            # Handle image uploads
            # Note: In your template the file input's name is "images[]"
            uploaded_files = request.files.getlist('images[]')
            for file in uploaded_files:
                if file and file.filename:
                    if allowed_file(file.filename):
                        # Create a secure and unique filename
                        original_filename = secure_filename(file.filename)
                        timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                        unique_filename = f"{timestamp}_{original_filename}"
                        
                        # Save file in the configured upload folder
                        file_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_filename)
                        file.save(file_path)
                        
                        # Create an image record for this listing
                        image = ListingImage(
                            listing_id=listing.id,
                            filename=unique_filename
                        )
                        db.session.add(image)
                    else:
                        flash(f'Invalid file type for {file.filename}. Allowed types: {", ".join(ALLOWED_EXTENSIONS)}', 'error')
                        return redirect(url_for('new_listing'))

            # Commit the new listing and image records
            db.session.commit()
            flash('Listing created successfully!', 'success')
            return redirect(url_for('dashboard'))

        except Exception as e:
            db.session.rollback()
            print(f"Error creating listing: {e}")
            flash('An error occurred while creating the listing', 'error')
            return redirect(url_for('new_listing'))

    # For GET request, pass listing=None so the form knows it's a new listing
    return render_template('listing_form.html', listing=None)



@app.route('/listing/<int:listing_id>/details')
def listing_details(listing_id):
    try:
        listing = Listing.query.get_or_404(listing_id)
        return render_template('listing_detail.html', listing=listing)
    except Exception as e:
        print(f"Error fetching listing details: {str(e)}")
        flash('Error fetching listing details', 'error')
        return redirect(url_for('list_listings'))

@app.route('/listings', methods=['GET'])
def list_listings():
    try:
        # Get filter parameters
        category = request.args.get('category')
        min_price = request.args.get('min_price', type=float)
        max_price = request.args.get('max_price', type=float)
        status = request.args.get('status', 'active')
        
        # Base query
        query = Listing.query.filter_by(status=status)
        
        # Apply filters
        if category:
            query = query.filter_by(category=category)
        if min_price is not None:
            query = query.filter(Listing.price >= min_price)
        if max_price is not None:
            query = query.filter(Listing.price <= max_price)
            
        # Order by most recent
        listings = query.order_by(Listing.created_at.desc()).all()
        
        if request.accept_mimetypes.best == 'application/json':
            return jsonify({
                'listings': [{
                    'id': listing.id,
                    'name': listing.name,
                    'description': listing.description,
                    'weight': listing.weight,
                    'price': listing.price,
                    'category': listing.category,
                    'seller_id': listing.seller_id,
                    'status': listing.status,
                    'created_at': listing.created_at.isoformat()
                } for listing in listings]
            })

        return render_template('marketplace.html', listings=listings)

    except Exception as e:
        if request.accept_mimetypes.best == 'application/json':
            return jsonify({'error': str(e)}), 500
        flash('An error occurred while fetching listings', 'error')
        return redirect(url_for('index'))
    
@app.route('/listing/<int:listing_id>/edit', methods=['GET', 'POST'])
@login_required
@seller_required
def edit_listing(listing_id):
    listing = Listing.query.get_or_404(listing_id)
    
    if listing.seller_id != current_user.id:
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        try:
            # Validate required fields
            if not request.form.get('name') or not request.form.get('price'):
                flash('Name and price are required', 'error')
                return render_template('listing_form.html', listing=listing)

            # Validate field lengths based on your model
            if len(request.form['name']) > 50:
                flash('Product name must be 50 characters or less', 'error')
                return render_template('listing_form.html', listing=listing)

            if request.form.get('description') and len(request.form['description']) > 50:
                flash('Description must be 50 characters or less', 'error')
                return render_template('listing_form.html', listing=listing)

            if request.form.get('weight') and len(request.form['weight']) > 10:
                flash('Weight must be 10 characters or less', 'error')
                return render_template('listing_form.html', listing=listing)

            # Validate price
            try:
                price = float(request.form['price'])
                if price < 0:
                    raise ValueError
            except ValueError:
                flash('Please enter a valid price', 'error')
                return render_template('listing_form.html', listing=listing)

            # Validate category
            valid_categories = ['gold', 'silver', 'platinum', 'palladium']
            if request.form['category'] not in valid_categories:
                flash('Invalid category selected', 'error')
                return render_template('listing_form.html', listing=listing)

            # Update the listing
            listing.name = request.form['name']
            listing.description = request.form['description']
            listing.weight = request.form['weight']
            listing.price = price
            listing.category = request.form['category']
            
            db.session.commit()
            flash('Listing updated successfully!', 'success')
            return redirect(url_for('dashboard'))
            
        except Exception as e:
            db.session.rollback()
            print(f"Error updating listing: {str(e)}")  # For debugging
            flash('An error occurred while updating the listing', 'error')
            return render_template('listing_form.html', listing=listing)
            
    # GET request - show form
    return render_template('listing_form.html', listing=listing)


@app.route('/listing/<int:listing_id>', methods=['GET', 'PUT', 'DELETE', 'POST'])  # Add POST to methods
@login_required
def listing_operations(listing_id):
    try:
        listing = Listing.query.get_or_404(listing_id)

        # Handle POST method with _method override for DELETE
        if request.method == 'POST' and request.form.get('_method') == 'DELETE':
            if listing.seller_id != current_user.id:
                flash('Unauthorized access', 'error')
                return redirect(url_for('dashboard'))
                
            db.session.delete(listing)
            db.session.commit()
            flash('Listing deleted successfully!', 'success')
            return redirect(url_for('dashboard'))

        # Rest of your existing route code...
        if request.method == 'GET':
            if request.accept_mimetypes.best == 'application/json':
                return jsonify({
                    'id': listing.id,
                    'name': listing.name,
                    # ... rest of your JSON response
                })
            return render_template('listing_detail.html', listing=listing)

        # Check seller authorization for PUT and DELETE
        if listing.seller_id != current_user.id:
            if request.accept_mimetypes.best == 'application/json':
                return jsonify({'error': 'Unauthorized to modify this listing'}), 403
            flash('Unauthorized access', 'error')
            return redirect(url_for('dashboard'))

        # Rest of your existing methods...

    except Exception as e:
        db.session.rollback()
        if request.accept_mimetypes.best == 'application/json':
            return jsonify({'error': str(e)}), 500
        flash('An error occurred', 'error')
        return redirect(url_for('dashboard'))
    

@app.route('/marketplace')
def marketplace():
    # Get all active listings
    listings = Listing.query.filter_by(status='active').order_by(Listing.created_at.desc()).all()
    return render_template('marketplace.html', listings=listings)

@app.route('/order/<int:order_id>/review', methods=['GET', 'POST'])
@login_required
def create_review(order_id):
    order = Order.query.get_or_404(order_id)
    
    # Check if user is part of the order
    if current_user.id not in [order.buyer_id, order.seller_id]:
        flash('You are not authorized to review this order.', 'error')
        return redirect(url_for('dashboard'))
    
    # Check if user can review
    if not current_user.can_review(order):
        flash('You have already submitted a review for this order or the order is not completed.', 'error')
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        rating = int(request.form.get('rating'))
        comment = request.form.get('comment')
        
        # Determine reviewee and their role
        if current_user.id == order.buyer_id:
            reviewee = order.seller
            reviewee_role = 'seller'
        else:
            reviewee = order.buyer
            reviewee_role = 'buyer'
        
        # Create the review
        review = Review(
            rating=rating,
            comment=comment,
            reviewer_id=current_user.id,
            reviewee_id=reviewee.id,
            reviewee_role=reviewee_role,
            order_id=order.id
        )
        
        db.session.add(review)
        db.session.commit()
        
        flash('Review submitted successfully!', 'success')
        return redirect(url_for('order_detail', order_id=order_id))
    
    return render_template('create_review.html', order=order)

@app.route('/user/<int:user_id>/reviews')
def user_reviews(user_id):
    user = User.query.get_or_404(user_id)
    
    # Get reviews received as seller and buyer
    seller_reviews = Review.query.filter_by(
        reviewee_id=user_id, 
        reviewee_role='seller'
    ).order_by(Review.created_at.desc()).all()
    
    buyer_reviews = Review.query.filter_by(
        reviewee_id=user_id, 
        reviewee_role='buyer'
    ).order_by(Review.created_at.desc()).all()
    
    return render_template('user_reviews.html',
                         user=user,
                         seller_reviews=seller_reviews,
                         buyer_reviews=buyer_reviews)

# Add this to complete the order creation process
@app.route('/listing/<int:listing_id>/purchase', methods=['POST'])
@login_required
def purchase_listing(listing_id):
    if current_user.active_role != 'buyer':
        flash('You must be in buyer mode to make purchases', 'error')
        return redirect(url_for('marketplace'))
        
    listing = Listing.query.get_or_404(listing_id)
    
    if listing.status != 'active':
        flash('This listing is no longer available', 'error')
        return redirect(url_for('marketplace'))
        
    if listing.seller_id == current_user.id:
        flash('You cannot purchase your own listing', 'error')
        return redirect(url_for('marketplace'))
    
    # Create new order
    order = Order(
        buyer_id=current_user.id,
        seller_id=listing.seller_id,
        status='completed'  # You might want to add payment processing here
    )
    
    # Update listing status
    listing.status = 'sold'
    
    db.session.add(order)
    db.session.commit()
    
    flash('Purchase successful! Please leave a review for the seller.', 'success')
    return redirect(url_for('order_detail', order_id=order.id))



@app.route('/cart/add/<int:listing_id>', methods=['POST'])
@login_required
def add_to_cart(listing_id):
    if current_user.active_role != 'buyer':
        flash('Please switch to buyer mode to make purchases', 'error')
        return redirect(url_for('marketplace'))
        
    listing = Listing.query.get_or_404(listing_id)
    
    if listing.status != 'active':
        flash('This item is no longer available', 'error')
        return redirect(url_for('marketplace'))
        
    if listing.seller_id == current_user.id:
        flash('You cannot buy your own listing', 'error')
        return redirect(url_for('marketplace'))
    
    # Check if item already in cart
    cart_item = CartItem.query.filter_by(
        user_id=current_user.id,
        listing_id=listing_id
    ).first()
    
    if cart_item:
        cart_item.quantity += 1
    else:
        cart_item = CartItem(
            user_id=current_user.id,
            listing_id=listing_id
        )
        db.session.add(cart_item)
    
    db.session.commit()
    flash('Item added to cart!', 'success')
    return redirect(url_for('view_cart'))

@app.route('/cart/remove/<int:item_id>')
@login_required
def remove_from_cart(item_id):
    cart_item = CartItem.query.get_or_404(item_id)
    
    if cart_item.user_id != current_user.id:
        flash('Unauthorized access', 'error')
        return redirect(url_for('view_cart'))
    
    db.session.delete(cart_item)
    db.session.commit()
    flash('Item removed from cart', 'success')
    return redirect(url_for('view_cart'))

@app.route('/cart')
@login_required
def view_cart():
    # Only clear session if this is a direct GET (not an AJAX or POST)
    if request.method == 'GET' and not request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        session.pop('checkout_shipping', None)
        session.pop('checkout_validation_type', None)
        session.pop('checkout_billing', None)
    cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
    total = sum(item.listing.price * item.quantity for item in cart_items)
    return render_template('cart.html', cart_items=cart_items, total=total, stripe_publishable_key=pub_stripe)

@app.route('/cart/fees')
@login_required
def cart_fees():
    cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
    shipping_info = session.get('checkout_shipping')
    if not shipping_info:
        # Do not calculate shipping if not saved yet
        return jsonify({
            'total_product_price': sum(item.listing.price * item.quantity for item in cart_items),
            'total_shipping': 0,
            'total_insurance': 0,
            'total_validation_fee': 0,
            'grand_total': sum(item.listing.price * item.quantity for item in cart_items),
            'shipping_breakdown': []
        })
    total_shipping, shipping_breakdown = calculate_shipping_for_cart(cart_items, shipping_info)
    total_insurance = sum(item.listing.price * item.quantity * 0.02 for item in cart_items)
    validation_type = session.get('checkout_validation_type', 'standard')
    per_item_validation_fee = 99.99 if validation_type == "premium" else 49.99
    total_validation_fee = sum(per_item_validation_fee * item.quantity for item in cart_items)
    total_product_price = sum(item.listing.price * item.quantity for item in cart_items)
    return jsonify({
        'total_product_price': total_product_price,
        'total_shipping': total_shipping,
        'total_insurance': total_insurance,
        'total_validation_fee': total_validation_fee,
        'grand_total': total_product_price + total_shipping + total_insurance + total_validation_fee,
        'shipping_breakdown': shipping_breakdown
    })

@app.route('/checkout/shipping', methods=['GET', 'POST'])
@login_required
def checkout_shipping():
    cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
    
    if not cart_items:
        flash('Your cart is empty', 'error')
        return redirect(url_for('view_cart'))

    if request.method == 'POST':
        # Validate and save new shipping info fields to session
        required_fields = [
            'shipping_name', 'shipping_address', 'shipping_city', 'shipping_state_code',
            'shipping_postal_code', 'shipping_country_code', 'shipping_is_residential',
            'shipping_phone', 'shipping_email'
        ]
        missing = [f for f in required_fields if not request.form.get(f)]
        if missing:
            flash('Please fill in all required shipping fields.', 'error')
            return redirect(url_for('checkout_shipping'))
        session['checkout_shipping'] = {
            'name': request.form.get('shipping_name'),
            'address': request.form.get('shipping_address'),
            'city': request.form.get('shipping_city'),
            'state_code': request.form.get('shipping_state_code'),
            'postal_code': request.form.get('shipping_postal_code'),
            'country_code': request.form.get('shipping_country_code'),
            'is_residential': request.form.get('shipping_is_residential') == 'true',
            'phone': request.form.get('shipping_phone'),
            'email': request.form.get('shipping_email')
        }
        session['checkout_validation_type'] = request.form.get('validation_type')
        return redirect(url_for('checkout_payment'))

    return render_template('checkout/shipping.html', cart_items=cart_items)



@app.route('/checkout_payment', methods=['POST'])
@login_required
def checkout_payment():
    try:
        cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
        if not cart_items:
            return jsonify({"error": "Cart is empty"}), 400

        form_data = session.get('checkout_data', {})
        shipping_data = session.get('checkout_shipping', {})
        validation_type = form_data.get('validation_type', 'standard')
        validation_fee = 99.99 if validation_type == 'premium' else 49.99

        # Group cart items by seller
        from collections import defaultdict
        items_by_seller = defaultdict(list)
        for item in cart_items:
            items_by_seller[item.listing.seller_id].append(item)

        for seller_id, items in items_by_seller.items():
            order = Order(
                buyer_id=current_user.id,
                seller_id=seller_id,
                status='pending',
                validation_type=validation_type,
                validation_status='pending',
                validation_fee=validation_fee,
                total_amount=sum(item.listing.price * item.quantity for item in items) + validation_fee
            )
            db.session.add(order)
            db.session.flush()

            # Save shipping/billing addresses for each order
            if shipping_data:
                db.session.add(ShippingAddress(
                    order_id=order.id,
                    name=shipping_data.get('name'),
                    address=shipping_data.get('address'),
                    city=shipping_data.get('city'),
                    state_code=shipping_data.get('state_code'),
                    postal_code=shipping_data.get('postal_code'),
                    country_code=shipping_data.get('country_code'),
                    is_residential=shipping_data.get('is_residential'),
                    phone=shipping_data.get('phone'),
                    email=shipping_data.get('email')
                ))

                if shipping_data.get("same_as_shipping") == "on":
                    db.session.add(BillingAddress(
                        order_id=order.id,
                        same_as_shipping=True,
                        full_name=shipping_data.get("shipping_full_name"),
                        street=shipping_data.get("shipping_street"),
                        city=shipping_data.get("shipping_city"),
                        state=shipping_data.get("shipping_state"),
                        zip=shipping_data.get("shipping_zip"),
                        country=shipping_data.get("shipping_country"),
                        phone=shipping_data.get("shipping_phone")
                    ))
                else:
                    db.session.add(BillingAddress(
                        order_id=order.id,
                        same_as_shipping=False,
                        full_name=shipping_data.get("billing_full_name"),
                        street=shipping_data.get("billing_street"),
                        city=shipping_data.get("billing_city"),
                        state=shipping_data.get("billing_state"),
                        zip=shipping_data.get("billing_zip"),
                        country=shipping_data.get("billing_country"),
                        phone=shipping_data.get("billing_phone")
                    ))

            for item in items:
                db.session.add(Transaction(
                    order_id=order.id,
                    listing_id=item.listing_id,
                    quantity=item.quantity,
                    price_at_time=item.listing.price
                ))
                item.listing.status = 'pending'
                db.session.delete(item)

        db.session.commit()

        session.pop("checkout_data", None)
        session.pop("payment_intent_id", None)

        return jsonify({"success": True}), 200

    except Exception as e:
        db.session.rollback()
        print(f"Checkout error: {e}")
        return jsonify({"error": "Failed to finalize order."}), 500



@app.route('/orders')
@login_required
def orders():
    if current_user.active_role == 'buyer':
        orders = Order.query.filter_by(buyer_id=current_user.id).order_by(Order.created_at.desc()).all()
    else:
        orders = Order.query.filter_by(seller_id=current_user.id).order_by(Order.created_at.desc()).all()
    return render_template('orders.html', orders=orders)

@app.route('/order/<int:order_id>')
@login_required
def order_detail(order_id):
    order = Order.query.get_or_404(order_id)
    
    if current_user.id not in [order.buyer_id, order.seller_id]:
        flash('Unauthorized access', 'error')
        return redirect(url_for('orders'))
        
    return render_template('order_detail.html', order=order)

@app.route('/order/<int:order_id>/status', methods=['POST'])
@login_required
def update_order_status(order_id):
    order = Order.query.get_or_404(order_id)
    
    if order.seller_id != current_user.id:
        flash('Unauthorized access', 'error')
        return redirect(url_for('orders'))
    
    new_status = request.form.get('status')
    if new_status in ['pending', 'completed', 'cancelled']:
        order.status = new_status
        db.session.commit()
        flash('Order status updated', 'success')
    
    return redirect(url_for('order_detail', order_id=order.id))

def calculate_cart_total():
    """Calculate the total price of all items in the cart"""
    if not current_user.is_authenticated:
        return 0
    cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
    return sum(item.listing.price * item.quantity for item in cart_items)

def process_payment(amount, payment_info):
    """Process payment through your payment processor"""
    # Implement your payment processing logic here
    # This is just a placeholder
    try:
        # Call your payment processor API
        # Example: stripe.charge.create(...)
        return True
    except Exception as e:
        raise PaymentError(str(e))

class PaymentError(Exception):
    """Custom exception for payment processing errors"""
    pass


def parse_weight(weight_str):
    """Parse a weight string like '20g', '1.5 ozt', '0.5kg' to grams (int)."""
    if not weight_str:
        return 1  # fallback
    match = re.match(r"([\d.]+)\s*(g|kg|ozt)?", weight_str.lower())
    if not match:
        return 1
    value, unit = match.groups()
    value = float(value)
    if unit == 'kg':
        return int(value * 1000)
    elif unit == 'ozt':
        return int(value * 31.1035)
    else:  # default to grams
        return int(value)


def build_address_from_user(user):
    return {
        "name": f"{user.first_name} {user.last_name}",
        "companyName": "Stackex Seller",  # or user.company if available
        "address1": user.address or "",
        "address2": None,
        "city": user.city or "",
        "stateCode": user.stateCode or "",
        "postalCode": user.postalCode or "",
        "countryCode": user.countryCode or "US",
        "isResidential": False,
        "phone": user.phone or "",
        "email": user.email or ""
    }

def build_address_from_shipping(shipping):
    return {
        "name": shipping.get("name", ""),
        "companyName": shipping.get("name", ""),
        "address1": shipping.get("address", ""),
        "address2": None,
        "city": shipping.get("city", ""),
        "stateCode": shipping.get("state_code", ""),
        "postalCode": shipping.get("postal_code", ""),
        "countryCode": shipping.get("country_code", "US"),
        "isResidential": shipping.get("is_residential", True),
        "phone": shipping.get("phone", ""),
        "email": shipping.get("email", "")
    }

WAREHOUSE_ADDRESS = {
    "name": "Stackex Warehouse",
    "companyName": "Stackex",
    "address1": "2555 Augustine Dr",
    "address2": None,
    "city": "Santa Clara",
    "stateCode": "CA",
    "postalCode": "95054",
    "countryCode": "US",
    "isResidential": False,
    "phone": "555-000-1111",
    "email": "warehouse@stackex.com"
}

def calculate_shipping_for_cart(cart_items, buyer_shipping_info):
    """
    For each cart item, calculate shipping cost for:
      1. Seller -> Warehouse
      2. Warehouse -> Buyer
    Returns total shipping cost and breakdown per item.
    """
    from cabrella import get_label_rates
    from datetime import datetime
    import pprint
    def pick_cheapest_rate(rates):
        if not rates:
            return None
        # Prefer isCheapest, fallback to lowest grandTotal
        cheapest = next((r for r in rates if r.get('isCheapest')), None)
        if not cheapest:
            cheapest = min(rates, key=lambda r: r.get('grandTotal', float('inf')))
        return cheapest
    total_shipping = 0
    breakdown = []
    for item in cart_items:
        listing = item.listing
        seller = listing.seller
        seller_address = build_address_from_user(seller)
        buyer_address = build_address_from_shipping(buyer_shipping_info)
        # Parcel info
        weight_g = parse_weight(listing.weight)
        parcel = {
            "value": int(round(listing.price)),
            "weight": max(1, weight_g),
            "length": max(1, int(round(listing.length or 1))),
            "width": max(1, int(round(listing.width or 1))),
            "height": max(1, int(round(listing.height or 1))),
            "predefinedPackage": None
        }
        insurance = {
            "value": int(round(listing.price * 0.01)),
            "currency": "USD"
        }
        option = {
            "shipDate": datetime.utcnow().strftime("%Y-%m-%d"),
            "signatureType": "NoSignature"
        }
        payment = {"PaymentType": "Cabrella"}
        # 1. Seller -> Warehouse
        payload1 = {
            "isReturn": False,
            "fromAddress": seller_address,
            "toAddress": WAREHOUSE_ADDRESS,
            "returnAddress": None,
            "parcel": parcel,
            "insurance": insurance,
            "option": option,
            "payment": payment
        }
        print("\n--- Seller to Warehouse Payload ---")
        pprint.pprint(payload1)
        rate_data1 = get_label_rates(payload1)
        print("--- Seller to Warehouse API Response ---")
        pprint.pprint(rate_data1)
        rates1 = rate_data1 if isinstance(rate_data1, list) else rate_data1.get('rates', [])
        rate1 = pick_cheapest_rate(rates1)
        cost1 = float(rate1.get('grandTotal', 0)) if rate1 else 0
        # 2. Warehouse -> Buyer
        payload2 = {
            "isReturn": False,
            "fromAddress": WAREHOUSE_ADDRESS,
            "toAddress": buyer_address,
            "returnAddress": None,
            "parcel": parcel,
            "insurance": insurance,
            "option": option,
            "payment": payment
        }
        print("\n--- Warehouse to Buyer Payload ---")
        pprint.pprint(payload2)
        rate_data2 = get_label_rates(payload2)
        print("--- Warehouse to Buyer API Response ---")
        pprint.pprint(rate_data2)
        rates2 = rate_data2 if isinstance(rate_data2, list) else rate_data2.get('rates', [])
        rate2 = pick_cheapest_rate(rates2)
        cost2 = float(rate2.get('grandTotal', 0)) if rate2 else 0
        total = cost1 + cost2
        total_shipping += total
        breakdown.append({
            "item_id": item.id,
            "listing_id": listing.id,
            "seller_to_warehouse": cost1,
            "warehouse_to_buyer": cost2,
            "total_shipping": total
        })
    return total_shipping, breakdown


def init_default_data():
    with app.app_context():
        db.drop_all()
        db.create_all()

        users = []
        for user_data in sample_users:
            user = User(
                first_name=user_data["first_name"],
                last_name=user_data["last_name"],
                email=user_data["email"],
                phone=user_data["phone"],
                role=user_data["role"],
                active_role=user_data["active_role"]
            )
            user.set_password(user_data["password"])
            
            # Add address fields if they exist (for sellers)
            if "address" in user_data:
                user.address = user_data["address"]
                user.city = user_data["city"]
                user.stateCode = user_data["stateCode"]
                user.postalCode = user_data["postalCode"]
                user.countryCode = user_data["countryCode"]
            
            db.session.add(user)
            users.append(user)

        db.session.commit()

        for listing_data in sample_listings:
            listing = Listing(
                name=listing_data["name"],
                description=listing_data["description"],
                weight=listing_data["weight"],
                length=listing_data.get("length"),
                width=listing_data.get("width"),
                height=listing_data.get("height"),
                price=listing_data["price"],
                category=listing_data["category"],
                seller_id=users[listing_data["seller_index"]].id
            )
            db.session.add(listing)
            db.session.flush()

            if "image" in listing_data:
                image = ListingImage(
                    listing_id=listing.id,
                    filename=listing_data["image"]
                )
                db.session.add(image)

        db.session.commit()


@app.route('/generate_shipping_label', methods=['POST'])
@login_required
@seller_required
def generate_shipping_label():
    try:
        # Support both JSON and form data
        if request.is_json:
            data = request.get_json()
            order_id = data.get('order_id')
        else:
            order_id = request.form.get('order_id')
        if not order_id:
            return jsonify({'error': 'Order ID is required'}), 400
        
        # Check if order exists and belongs to current user
        order = Order.query.get(order_id)
        if not order or order.seller_id != current_user.id:
            return jsonify({'error': 'Order not found or unauthorized'}), 404
        
        # Check if shipping label already exists for this order
        existing_label = ShippingLabel.query.filter_by(order_id=order_id).first()
        if existing_label:
            # Return existing label URL
            return jsonify({
                'pdf_url': existing_label.pdf_url,
                'message': 'Existing shipping label found',
                'created_at': existing_label.created_at.isoformat()
            })
        
        # Generate new shipping label
        # --- Build payload for Cabrella (match doc style) ---
        # 1. Get seller info from sample_users
        seller_email = order.seller.email if order and order.seller else None
        seller_data = None
        for user in sample_users:
            if user.get('email') == seller_email:
                seller_data = user
                break
        if not seller_data:
            return jsonify({'error': 'Seller data not found in sample_users'}), 400
        fromAddress = {
            "name": f"{seller_data['first_name']} {seller_data['last_name']}",
            "companyName": "Cabrella LLC",  # Example, adjust as needed
            "address1": seller_data.get("address", ""),
            "address2": None,
            "city": seller_data.get("city", ""),
            "stateCode": seller_data.get("stateCode", ""),
            "postalCode": seller_data.get("postalCode", ""),
            "countryCode": seller_data.get("countryCode", "US"),
            "isResidential": True,
            "phone": seller_data.get("phone", ""),
            "email": seller_data.get("email", "")
        }
        # 2. Manually set toAddress (match doc style)
        toAddress = {
            "name": "Stackex",
            "companyName": "Stackex warehouse",
            "address1": "2555 Augustine Dr",
            "address2": None,
            "city": "Santa Clara",
            "stateCode": "CA",
            "postalCode": "95054",
            "countryCode": "US",
            "isResidential": False,
            "phone": "213-444-5555",
            "email": "johnsmith@cabrella.com"
        }
        # 3. Get product info from sample_listings (by product name)
        transaction = order.transactions[0] if order.transactions else None
        listing = transaction.listing if transaction else None
        product_data = None
        if listing:
            for prod in sample_listings:
                if prod["name"] == listing.name:
                    product_data = prod
                    break
        if not product_data:
            return jsonify({'error': 'Product data not found in sample_listings'}), 400
        # 4. Use product dimensions and price (match doc style)
        parcel = {
            "value": int(round(float(product_data["price"]))),
            "weight": max(1, int(round(float(product_data["weight"].replace("g", ""))))),
            "length": max(1, int(round(float(product_data["length"])))),
            "width": max(1, int(round(float(product_data["width"])))),
            "height": max(1, int(round(float(product_data["height"])))),
            "predefinedPackage": None
        }
        # 5. Insurance is 1% of product price (match doc style)
        insurance_value = int(round(float(product_data["price"]) * 0.01))
        insurance = {
            "value": insurance_value,
            "currency": "USD"
        }
        option = {
            "shipDate": datetime.utcnow().strftime("%Y-%m-%d"),
            "signatureType": "NoSignature"
        }
        payment = {
            "PaymentType": "Cabrella"
        }
        payload = {
            "isReturn": False,
            "fromAddress": fromAddress,
            "toAddress": toAddress,
            "returnAddress": None,
            "parcel": parcel,
            "insurance": insurance,
            "option": option,
            "payment": payment
        }
        # --- Call get_label_rates with the constructed payload ---
        rate_data = get_label_rates(payload)
        
        if isinstance(rate_data, list) and len(rate_data) > 0:
            first_rate = rate_data[0]
            shipment_id = first_rate.get('shipmentId')
            rate_id = first_rate.get('rateId') or first_rate.get('id')
        else:
            # Handle dictionary response
            if isinstance(rate_data, dict):
                rates = rate_data.get('rates')
                details = rate_data.get('details')
                if rates and isinstance(rates, list) and len(rates) > 0:
                    shipment_id = rate_data.get('shipmentId')
                    rate_id = rates[0].get('rateId') or rates[0].get('id')
                elif details and isinstance(details, dict):
                    shipment_id = details.get('shipmentId')
                    rate_id = details.get('id')
        
        if shipment_id and rate_id:
            purchase_data = purchase_label(shipment_id, rate_id)
            # Try to extract the PDF label URL from the purchase_data
            pdf_url = purchase_data.get('labelPdfUrl') or purchase_data.get('labelUrl') or purchase_data.get('label_url') or purchase_data.get('pdf_url')
            
            # Extract transaction ID from purchase response
            transaction_id = purchase_data.get('transactionId') or purchase_data.get('transaction_id') or purchase_data.get('id')
            
            if pdf_url:
                # Save the shipping label to database
                shipping_label = ShippingLabel(
                    order_id=order_id,
                    pdf_url=pdf_url,
                    shipment_id=shipment_id,
                    rate_id=rate_id,
                    transaction_id=transaction_id
                )
                db.session.add(shipping_label)
                db.session.commit()
                
                return jsonify({
                    'pdf_url': pdf_url,
                    'message': 'New shipping label generated successfully',
                    'created_at': shipping_label.created_at.isoformat(),
                    'transaction_id': transaction_id
                })
            else:
                return jsonify({'error': 'No PDF label URL found', 'purchase_response': purchase_data}), 400
        else:
            return jsonify({'error': 'No valid rate found', 'rate_response': rate_data}), 400
            
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500



@app.route('/admin/received_orders')
@login_required
def admin_received_orders():
    if current_user.active_role != 'admin':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))
    # Filter out orders with status 'cart' to prevent duplicates
    orders = Order.query.filter(Order.status != 'cart').order_by(Order.created_at.desc()).all()
    orders_data = []
    for order in orders:
        product_names = [t.listing.name for t in order.transactions]
        admin_shipping_label = AdminShippingLabel.query.filter_by(order_id=order.id).first()
        orders_data.append({
            "id": order.id,
            "date": order.created_at,
            "products": product_names,
            "status": order.status,
            "buyer": order.buyer,
            "seller": order.seller,
            "admin_shipping_label": admin_shipping_label
        })
    return render_template('admin_received_orders.html', orders=orders_data)

@app.route('/admin/order_tracking')
@login_required
def admin_order_tracking():
    if current_user.active_role != 'admin':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))
    
    # Get all orders with their tracking information
    orders = Order.query.filter(Order.status != 'cart').order_by(Order.created_at.desc()).all()
    orders_data = []
    
    for order in orders:
        product_names = [t.listing.name for t in order.transactions]
        admin_shipping_label = AdminShippingLabel.query.filter_by(order_id=order.id).first()
        seller_shipping_label = ShippingLabel.query.filter_by(order_id=order.id).first()
        
        # Get tracking data for labels that have transaction IDs
        admin_tracking_data = None
        seller_tracking_data = None
        
        if admin_shipping_label and admin_shipping_label.transaction_id:
            try:
                admin_tracking_data = get_tracking_data(admin_shipping_label.transaction_id)
            except Exception as e:
                print(f"Error getting admin tracking data for order {order.id}: {e}")
                admin_tracking_data = {"error": str(e)}
        
        if seller_shipping_label and seller_shipping_label.transaction_id:
            try:
                seller_tracking_data = get_tracking_data(seller_shipping_label.transaction_id)
            except Exception as e:
                print(f"Error getting seller tracking data for order {order.id}: {e}")
                seller_tracking_data = {"error": str(e)}
        
        # Get tracking information from shipping labels
        tracking_info = {
            'admin_label': admin_shipping_label,
            'seller_label': seller_shipping_label,
            'admin_tracking': admin_tracking_data,
            'seller_tracking': seller_tracking_data,
            'has_tracking': bool(admin_shipping_label or seller_shipping_label)
        }
        
        orders_data.append({
            "id": order.id,
            "date": order.created_at,
            "products": product_names,
            "status": order.status,
            "buyer": order.buyer,
            "seller": order.seller,
            "tracking_info": tracking_info
        })
    
    return render_template('admin_order_tracking.html', orders=orders_data, tracking_endpoint_base='/admin/get_tracking_data')

@app.route('/admin/get_tracking_data/<transaction_id>')
@login_required
def admin_get_tracking_data(transaction_id):
    if current_user.active_role != 'admin':
        return jsonify({'error': 'Unauthorized access'}), 403
    
    try:
        tracking_data = get_tracking_data(transaction_id)
        return jsonify(tracking_data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# Buyer-facing order tracking dashboard (shows only the current buyer's orders)
@app.route('/order_tracking')
@login_required
def order_tracking():
    if current_user.active_role != 'buyer':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))

    orders = Order.query.filter(
        Order.status != 'cart',
        Order.buyer_id == current_user.id
    ).order_by(Order.created_at.desc()).all()

    orders_data = []
    for order in orders:
        product_names = [t.listing.name for t in order.transactions]
        admin_shipping_label = AdminShippingLabel.query.filter_by(order_id=order.id).first()
        seller_shipping_label = ShippingLabel.query.filter_by(order_id=order.id).first()

        admin_tracking_data = None
        seller_tracking_data = None

        if admin_shipping_label and getattr(admin_shipping_label, 'transaction_id', None):
            try:
                admin_tracking_data = get_tracking_data(admin_shipping_label.transaction_id)
            except Exception as e:
                admin_tracking_data = { 'error': str(e) }

        if seller_shipping_label and getattr(seller_shipping_label, 'transaction_id', None):
            try:
                seller_tracking_data = get_tracking_data(seller_shipping_label.transaction_id)
            except Exception as e:
                seller_tracking_data = { 'error': str(e) }

        tracking_info = {
            'admin_label': admin_shipping_label,
            'seller_label': seller_shipping_label,
            'admin_tracking': admin_tracking_data,
            'seller_tracking': seller_tracking_data,
            'has_tracking': bool(admin_shipping_label or seller_shipping_label)
        }

        orders_data.append({
            'id': order.id,
            'date': order.created_at,
            'products': product_names,
            'status': order.status,
            'buyer': order.buyer,
            'seller': order.seller,
            'tracking_info': tracking_info,
        })

    return render_template(
        'admin_order_tracking.html',
        orders=orders_data,
        tracking_endpoint_base='/get_tracking_data',
        show_admin_column=True,
        back_url=url_for('dashboard'),
        back_text='Back to Dashboard'
    )

@app.route('/seller/order_tracking')
@login_required
def seller_order_tracking():
    if current_user.active_role != 'seller':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))

    orders = Order.query.filter(
        Order.status != 'cart',
        Order.seller_id == current_user.id
    ).order_by(Order.created_at.desc()).all()

    orders_data = []
    for order in orders:
        product_names = [t.listing.name for t in order.transactions]
        seller_shipping_label = ShippingLabel.query.filter_by(order_id=order.id).first()

        seller_tracking_data = None
        if seller_shipping_label and getattr(seller_shipping_label, 'transaction_id', None):
            try:
                seller_tracking_data = get_tracking_data(seller_shipping_label.transaction_id)
            except Exception as e:
                seller_tracking_data = { 'error': str(e) }

        tracking_info = {
            'admin_label': None,
            'seller_label': seller_shipping_label,
            'admin_tracking': None,
            'seller_tracking': seller_tracking_data,
            'has_tracking': bool(seller_shipping_label)
        }

        orders_data.append({
            'id': order.id,
            'date': order.created_at,
            'products': product_names,
            'status': order.status,
            'buyer': order.buyer,
            'seller': order.seller,
            'tracking_info': tracking_info,
        })

    return render_template(
        'admin_order_tracking.html',
        orders=orders_data,
        tracking_endpoint_base='/get_tracking_data',
        show_admin_column=False,
        back_url=url_for('dashboard'),
        back_text='Back to Dashboard'
    )

@app.route('/get_tracking_data/<transaction_id>')
@login_required
def get_tracking_data_public(transaction_id):
    try:
        tracking_data = get_tracking_data(transaction_id)
        return jsonify(tracking_data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/admin/generate_shipping_label_form/<int:order_id>', methods=['GET'])
@login_required
def admin_generate_shipping_label_form(order_id):
    if current_user.active_role != 'admin':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))
    order = Order.query.get_or_404(order_id)
    from datetime import datetime
    today = datetime.utcnow().strftime('%Y-%m-%d')
    return render_template('admin_generate_shipping_label_form.html', order=order, today=today)

@app.route('/admin/generate_shipping_label/<int:order_id>', methods=['POST'])
@login_required
def admin_generate_shipping_label(order_id):
    if current_user.active_role != 'admin':
        flash('Unauthorized access', 'error')
        return redirect(url_for('dashboard'))
    order = Order.query.get_or_404(order_id)
    # Get shipping address for this order
    shipping_address = order.shipping_address
    if not shipping_address:
        flash('No shipping address found for this order.', 'error')
        return redirect(url_for('admin_received_orders'))
    # Get seller info for the order
    seller = order.seller
    seller_address = build_address_from_user(seller)
    
    # Convert shipping address model to dict for build_address_from_shipping
    shipping_dict = {
        'name': shipping_address.name,
        'company_name': shipping_address.name,
        'address': shipping_address.address,
        'city': shipping_address.city,
        'state_code': shipping_address.state_code,
        'postal_code': shipping_address.postal_code,
        'country_code': shipping_address.country_code,
        'is_residential': shipping_address.is_residential,
        'phone': shipping_address.phone,
        'email': shipping_address.email
    }
    to_address = build_address_from_shipping(shipping_dict)
    
    # Get product info from the order
    transaction = order.transactions[0] if order.transactions else None
    listing = transaction.listing if transaction else None
    
    if not listing:
        return jsonify({
            'success': False,
            'error': 'No product found for this order.'
        }), 400
    
    # Parse weight and get dimensions
    weight_g = parse_weight(listing.weight)
    from datetime import datetime
    payload = {
        "isReturn": False,
        "fromAddress": WAREHOUSE_ADDRESS,  # Seller address
        "toAddress": to_address,  # Warehouse address (same as seller route)
        "returnAddress": None,
        "parcel": {
            "value": int(round(listing.price)),
            "weight": max(1, weight_g),
            "length": max(1, int(round(listing.length or 1))),
            "width": max(1, int(round(listing.width or 1))),
            "height": max(1, int(round(listing.height or 1))),
            "predefinedPackage": None
        },
        "insurance": {
            "value": int(round(listing.price * 0.01)),
            "currency": "USD"
        },
        "option": {
            "shipDate": datetime.utcnow().strftime("%Y-%m-%d"),
            "signatureType": "NoSignature"
        },
        "payment": {
            "PaymentType": "Cabrella"
        }
    }
    from cabrella import get_label_rates, purchase_label
    try:
        rate_data = get_label_rates(payload)
        shipment_id = None
        rate_id = None
        if isinstance(rate_data, list) and len(rate_data) > 0:
            first_rate = rate_data[0]
            shipment_id = first_rate.get('shipmentId')
            rate_id = first_rate.get('rateId') or first_rate.get('id')
        else:
            if isinstance(rate_data, dict):
                rates = rate_data.get('rates')
                details = rate_data.get('details')
                if rates and isinstance(rates, list) and len(rates) > 0:
                    shipment_id = rate_data.get('shipmentId')
                    rate_id = rates[0].get('rateId') or rates[0].get('id')
                elif details and isinstance(details, dict):
                    shipment_id = details.get('shipmentId')
                    rate_id = details.get('id')
        if shipment_id and rate_id:
            purchase_data = purchase_label(shipment_id, rate_id)
            pdf_url = purchase_data.get('labelPdfUrl') or purchase_data.get('labelUrl') or purchase_data.get('label_url') or purchase_data.get('pdf_url')
            
            # Extract transaction ID from purchase response
            transaction_id = purchase_data.get('transactionId') or purchase_data.get('transaction_id') or purchase_data.get('id')
            
            if pdf_url:
                admin_shipping_label = AdminShippingLabel(
                    order_id=order_id,
                    pdf_url=pdf_url,
                    shipment_id=shipment_id,
                    rate_id=rate_id,
                    transaction_id=transaction_id
                )
                db.session.add(admin_shipping_label)
                db.session.commit()
                flash('Admin shipping label generated and saved!', 'success')
                # Return JSON response with PDF URL for immediate opening
                return jsonify({
                    'success': True,
                    'pdf_url': pdf_url,
                    'message': 'Admin shipping label generated successfully!',
                    'transaction_id': transaction_id
                })
            else:
                flash('No PDF label URL found.', 'error')
                return jsonify({
                    'success': False,
                    'error': 'No PDF label URL found.'
                }), 400
        else:
            flash('No valid rate found.', 'error')
            return jsonify({
                'success': False,
                'error': 'No valid rate found.'
            }), 400
    except Exception as e:
        db.session.rollback()
        flash(f'Error generating label: {e}', 'error')
        return redirect(url_for('admin_received_orders'))

@app.route('/test-shipping-calc')
@login_required
def test_shipping_calc():
    # Get cart items for current user
    cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
    # Use shipping info from session or provide a sample
    shipping_info = session.get('checkout_shipping')
    if not shipping_info:
        # Fallback sample shipping info
        shipping_info = {
            'name': f'{current_user.first_name} {current_user.last_name}',
            'company_name': '',
            'address': '123 Buyer St',
            'city': 'Austin',
            'state_code': 'TX',
            'postal_code': '73301',
            'country_code': 'US',
            'is_residential': True,
            'phone': current_user.phone or '555-111-2222',
            'email': current_user.email
        }
    total_shipping, breakdown = calculate_shipping_for_cart(cart_items, shipping_info)
    return jsonify({
        'total_shipping': total_shipping,
        'breakdown': breakdown
    })

@app.route('/cart/save-shipping', methods=['POST'])
@login_required
def save_cart_shipping():
    try:
        if request.is_json:
            data = request.get_json()
        else:
            data = request.form
        # Validate required shipping fields
        required_shipping = [
            'shipping_name', 'shipping_address', 'shipping_city', 'shipping_state_code',
            'shipping_postal_code', 'shipping_country_code', 'shipping_is_residential',
            'shipping_phone', 'shipping_email'
        ]
        missing_shipping = [f for f in required_shipping if not data.get(f)]
        same_as_shipping = data.get('same_as_shipping') == 'on'
        required_billing = [
            'billing_full_name', 'billing_phone', 'billing_street', 'billing_city',
            'billing_state', 'billing_zip', 'billing_country'
        ]
        missing_billing = []
        if not same_as_shipping:
            missing_billing = [f for f in required_billing if not data.get(f)]
        if missing_shipping:
            return jsonify({'success': False, 'error': 'Missing required shipping fields: ' + ', '.join(missing_shipping)}), 400
        if missing_billing:
            return jsonify({'success': False, 'error': 'Missing required billing fields: ' + ', '.join(missing_billing)}), 400
        # Save to session
        session['checkout_shipping'] = {
            'name': data.get('shipping_name'),
            'address': data.get('shipping_address'),
            'city': data.get('shipping_city'),
            'state_code': data.get('shipping_state_code'),
            'postal_code': data.get('shipping_postal_code'),
            'country_code': data.get('shipping_country_code'),
            'is_residential': data.get('shipping_is_residential') == 'true',
            'phone': data.get('shipping_phone'),
            'email': data.get('shipping_email')
        }
        session['checkout_validation_type'] = data.get('validation_type')
        session['checkout_billing'] = {
            'same_as_shipping': same_as_shipping,
            'full_name': data.get('billing_full_name'),
            'phone': data.get('billing_phone'),
            'street': data.get('billing_street'),
            'city': data.get('billing_city'),
            'state': data.get('billing_state'),
            'zip': data.get('billing_zip'),
            'country': data.get('billing_country')
        } if not same_as_shipping else {'same_as_shipping': True}
        # Get cart items and group by seller
        cart_items = CartItem.query.filter_by(user_id=current_user.id).all()
        if not cart_items:
            return jsonify({'success': False, 'error': 'Cart is empty'}), 400
        from collections import defaultdict
        items_by_seller = defaultdict(list)
        for item in cart_items:
            items_by_seller[item.listing.seller_id].append(item)
        # Create or find orders for each seller
        orders_created = []
        for seller_id, items in items_by_seller.items():
            # Find existing pending order for this buyer-seller combination
            order = Order.query.filter_by(
                buyer_id=current_user.id,
                seller_id=seller_id,
                status='cart'
            ).first()
            if not order:
                # Create new order
                order = Order(
                    buyer_id=current_user.id,
                    seller_id=seller_id,
                    status='cart',
                    validation_type=data.get('validation_type', 'standard'),
                    validation_status='pending',
                    validation_fee=99.99 if data.get('validation_type') == 'premium' else 49.99,
                    total_amount=sum(item.listing.price * item.quantity for item in items)
                )
                db.session.add(order)
                db.session.flush()  # To get order.id
                # Add cart items as transactions
                for item in items:
                    from models import Transaction
                    db.session.add(Transaction(
                        order_id=order.id,
                        listing_id=item.listing_id,
                        quantity=item.quantity,
                        price_at_time=item.listing.price
                    ))
            orders_created.append(order)
        # Save shipping address for each order (each seller gets the same buyer shipping address)
        for order in orders_created:
            # Remove any existing shipping address for this order
            ShippingAddress.query.filter_by(order_id=order.id).delete()
            db.session.add(ShippingAddress(
                order_id=order.id,
                name=data.get('shipping_name'),
                address=data.get('shipping_address'),
                city=data.get('shipping_city'),
                state_code=data.get('shipping_state_code'),
                postal_code=data.get('shipping_postal_code'),
                country_code=data.get('shipping_country_code'),
                is_residential=data.get('shipping_is_residential') == 'true',
                phone=data.get('shipping_phone'),
                email=data.get('shipping_email')
            ))
        db.session.commit()
        # Calculate shipping only now
        shipping_info = session['checkout_shipping']
        total_shipping, shipping_breakdown = calculate_shipping_for_cart(cart_items, shipping_info)
        # Save shipping breakdown and total in session for later use
        session['shipping_breakdown'] = shipping_breakdown
        session['total_shipping'] = total_shipping
        return jsonify({
            'success': True, 
            'total_shipping': total_shipping, 
            'shipping_breakdown': shipping_breakdown,
            'orders_created': [order.id for order in orders_created]
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

if __name__ == '__main__':
    db.init_app(app)
    # init_default_data()
    app.run(host='0.0.0.0', debug=True)




