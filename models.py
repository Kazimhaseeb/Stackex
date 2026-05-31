from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
from enum import Enum

db = SQLAlchemy()

class UserRole(Enum):
    BUYER = 'buyer'
    SELLER = 'seller'
    BOTH = 'both'
    ADMIN = 'admin'

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    first_name = db.Column(db.String(100))
    last_name = db.Column(db.String(100))
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20))
    password_hash = db.Column(db.String(200))
    role = db.Column(db.String(20), default='buyer')
    active_role = db.Column(db.String(20), default='buyer')
    reset_token = db.Column(db.String(100), unique=True)
    reset_token_expires = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Address fields for sellers
    address = db.Column(db.String(200))
    city = db.Column(db.String(100))
    stateCode = db.Column(db.String(10))
    postalCode = db.Column(db.String(20))
    countryCode = db.Column(db.String(10))
    
    purchases = db.relationship('Order', foreign_keys='Order.buyer_id', back_populates='buyer')
    sales = db.relationship('Order', foreign_keys='Order.seller_id', back_populates='seller')

    # NEW FIELD FOR STRIPE
    stripe_account_id = db.Column(db.String(100), unique=True, nullable=True) 
    stripe_customer_id = db.Column(db.String(255), nullable=True)  

    # Methods for User class
    def get_average_rating(self, role=None):
        reviews = Review.query.filter_by(reviewee_id=self.id)
        if role:
            reviews = reviews.filter_by(reviewee_role=role)
        ratings = [review.rating for review in reviews.all()]
        return sum(ratings) / len(ratings) if ratings else 0

    def get_review_count(self, role=None):
        reviews = Review.query.filter_by(reviewee_id=self.id)
        if role:
            reviews = reviews.filter_by(reviewee_role=role)
        return reviews.count()

    def can_review(self, order):
        if not order.status == 'completed':
            return False
        if self.id not in [order.buyer_id, order.seller_id]:
            return False
        existing_review = Review.query.filter_by(reviewer_id=self.id, order_id=order.id).first()
        return not existing_review

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


# Define the rest of your models: Order, Listing, etc.
class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default='pending')
    validation_type = db.Column(db.String(20))
    validation_status = db.Column(db.String(20))
    validation_fee = db.Column(db.Float)
    total_amount = db.Column(db.Float)
    tracking_number = db.Column(db.String(100))
    estimated_delivery = db.Column(db.DateTime)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    # New fields for order cost breakdown
    # shipping_fee = db.Column(db.Float, default=0)
    # insurance_fee = db.Column(db.Float, default=0)
    
    # Relationships using back_populates instead of backref
    buyer = db.relationship('User', foreign_keys=[buyer_id], back_populates='purchases')
    seller = db.relationship('User', foreign_keys=[seller_id], back_populates='sales')
    status_history = db.relationship('OrderStatusHistory', back_populates='order', lazy=True)
    transactions = db.relationship('Transaction', back_populates='order')
    shipping_address = db.relationship('ShippingAddress', back_populates='order', uselist=False)
    billing_address = db.relationship('BillingAddress', back_populates='order', uselist=False)
    payment = db.relationship('Payment', back_populates='order', uselist=False)
    
    @property
    def total(self):
        return sum(transaction.price_at_time * transaction.quantity for transaction in self.transactions)

class ShippingAddress(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    company_name = db.Column(db.String(100), nullable=True)
    address = db.Column(db.String(200), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    state_code = db.Column(db.String(10), nullable=False)
    postal_code = db.Column(db.String(20), nullable=False)
    country_code = db.Column(db.String(10), nullable=False)
    is_residential = db.Column(db.Boolean, nullable=False, default=True)
    phone = db.Column(db.String(20), nullable=False)
    email = db.Column(db.String(120), nullable=False)

    # Updated relationship
    order = db.relationship('Order', back_populates='shipping_address')

class BillingAddress(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    same_as_shipping = db.Column(db.Boolean, default=False)
    full_name = db.Column(db.String(100))
    street = db.Column(db.String(200))
    city = db.Column(db.String(100))
    state = db.Column(db.String(100))
    zip = db.Column(db.String(20))
    country = db.Column(db.String(100))
    phone = db.Column(db.String(20))
    
    # Updated relationship
    order = db.relationship('Order', back_populates='billing_address')

class Payment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    payment_method = db.Column(db.String(50), nullable=False)
    card_number = db.Column(db.String(4))  # Store last 4 digits only
    card_expiry = db.Column(db.String(7))  # Store MM/YYYY
    card_name = db.Column(db.String(100))
    amount = db.Column(db.Float, nullable=False)
    validation_fee = db.Column(db.Float, nullable=False)
    total_amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default='pending')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Updated relationship
    order = db.relationship('Order', back_populates='payment')

class OrderStatusHistory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    status = db.Column(db.String(50), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    comment = db.Column(db.Text)
    order = db.relationship('Order', back_populates='status_history')


    def _repr_(self):
        return f'<OrderStatusHistory {self.order_id}: {self.status}>'

# Add these models to your existing models
class CartItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False)
    quantity = db.Column(db.Integer, default=1)
    added_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='cart_items')
    listing = db.relationship('Listing', backref='cart_items')

# Add the OrderStatus enum
class OrderStatus(Enum):
    PENDING = 'pending'
    VALIDATION_REQUESTED = 'validation_requested'
    VALIDATION_COMPLETED = 'validation_completed'
    PAYMENT_COMPLETED = 'payment_completed'
    PROCESSING = 'processing'
    SHIPPED = 'shipped'
    DELIVERED = 'delivered'
    COMPLETED = 'completed'
    CANCELLED = 'cancelled'

class Transaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False)
    quantity = db.Column(db.Integer, default=1)
    price_at_time = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Use back_populates instead of backref
    order = db.relationship('Order', back_populates='transactions')
    listing = db.relationship('Listing', back_populates='transactions')

class Review(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    rating = db.Column(db.Integer, nullable=False)  # e.g., 1-5 stars
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Who wrote the review
    reviewer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    reviewer = db.relationship('User', foreign_keys=[reviewer_id], backref='reviews_given')
    
    # Who received the review
    reviewee_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    reviewee = db.relationship('User', foreign_keys=[reviewee_id], backref='reviews_received')
    
    # The role of the person being reviewed (buyer or seller)
    reviewee_role = db.Column(db.String(20), nullable=False)
    
    # Link to the order that this review is for
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    order = db.relationship('Order', backref='reviews')
    
    def _repr_(self):
        return f'<Review {self.reviewer.first_name} -> {self.reviewee.first_name} ({self.rating} stars)>'

class Listing(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(300))
    weight = db.Column(db.String(10))
    length = db.Column(db.Float)  # in inches
    width = db.Column(db.Float)   # in inches
    height = db.Column(db.Float)  # in inches
    price = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(50))  # gold, silver, platinum, palladium
    status = db.Column(db.String(20), default='active')  # active, sold, inactive
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    seller = db.relationship('User', backref='listings')
    images = db.relationship('ListingImage', backref='listing', cascade='all, delete-orphan')
    # Changed to back_populates to match Transaction model
    transactions = db.relationship('Transaction', back_populates='listing')

class ListingImage(db.Model):
    _tablename_ = 'listing_images'
    
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id', ondelete='CASCADE'))
    filename = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def _repr_(self):
        return f'<ListingImage {self.filename}>'

class ShippingLabel(db.Model):
    _tablename_ = 'shipping_labels'
    
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id', ondelete='CASCADE'), nullable=False)
    pdf_url = db.Column(db.String(500), nullable=False)
    shipment_id = db.Column(db.String(100))
    rate_id = db.Column(db.String(100))
    transaction_id = db.Column(db.String(100))  # Added transaction_id field
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationship
    order = db.relationship('Order', backref='shipping_labels')
    
    def _repr_(self):
        return f'<ShippingLabel {self.order_id}: {self.pdf_url}>'

class AdminShippingLabel(db.Model):
    __tablename__ = 'admin_shipping_labels'

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id', ondelete='CASCADE'), nullable=False)
    pdf_url = db.Column(db.String(500), nullable=False)
    shipment_id = db.Column(db.String(100))
    rate_id = db.Column(db.String(100))
    transaction_id = db.Column(db.String(100))  # Added transaction_id field
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationship
    order = db.relationship('Order', backref='admin_shipping_labels')

    def __repr__(self):
        return f'<AdminShippingLabel {self.order_id}: {self.pdf_url}>'