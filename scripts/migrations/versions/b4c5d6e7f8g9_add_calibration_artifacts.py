"""Add calibration artifacts to model registry

Revision ID: b4c5d6e7f8g9
Revises: a3b4c5d6e7f8_add_security_fields
Create Date: 2025-08-14 17:15:00

"""
from alembic import op
import sqlalchemy as sa
import json
import os
import hashlib
from datetime import datetime

# revision identifiers, used by Alembic
revision = 'add_calibration_artifacts'
down_revision = 'add_trading_safety'
branch_labels = None
depends_on = None

def calculate_sha256(filepath):
    """Calculate SHA256 checksum of a file."""
    sha256_hash = hashlib.sha256()
    with open(filepath, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()

def upgrade():
    """Add new ML artifacts to model registry."""
    
    # Load manifest to get checksums
    model_dir = os.getenv('MODEL_DIR', '/app/production_artifacts')
    manifest_path = os.path.join(model_dir, 'artifact_manifest.json')
    
    print(f"Looking for manifest at: {manifest_path}")
    
    if os.path.exists(manifest_path):
        print("Found manifest file, loading artifact information...")
        with open(manifest_path, 'r') as f:
            manifest = json.load(f)
        
        # Extract checksums from manifest
        artifacts_to_add = []
        
        # Map artifact names from manifest to registry names
        artifact_mapping = {
            'frontier_pipeline': 'frontier_model_lgbm_faiss',
            'frontier_calibration_set': 'frontier_calibration_set',
            'faiss_index': 'faiss_index',
            'faiss_index_labels': 'faiss_embedding_labels'
        }
        
        for artifact in manifest['artifacts']:
            if artifact['name'] in artifact_mapping:
                artifacts_to_add.append({
                    'artifact_name': artifact_mapping[artifact['name']],
                    'artifact_version': artifact['version'],
                    'file_path': artifact['path'],
                    'file_checksum_sha256': artifact['sha256'],
                    'created_at': datetime.utcnow(),
                    'updated_at': datetime.utcnow()
                })
                print(f"  - Adding {artifact_mapping[artifact['name']]} v{artifact['version']}")
        
        # Also add exit model if present
        for artifact in manifest['artifacts']:
            if artifact['name'] == 'exit_pipeline':
                artifacts_to_add.append({
                    'artifact_name': 'exit_model_mcc',
                    'artifact_version': artifact['version'],
                    'file_path': artifact['path'],
                    'file_checksum_sha256': artifact['sha256'],
                    'created_at': datetime.utcnow(),
                    'updated_at': datetime.utcnow()
                })
                print(f"  - Adding exit_model_mcc v{artifact['version']}")
        
        # Insert using Alembic's op.bulk_insert
        if artifacts_to_add:
            op.bulk_insert(
                sa.table('model_registry',
                    sa.column('artifact_name', sa.String),
                    sa.column('artifact_version', sa.String),
                    sa.column('file_path', sa.Text),
                    sa.column('file_checksum_sha256', sa.String),
                    sa.column('created_at', sa.DateTime),
                    sa.column('updated_at', sa.DateTime)
                ),
                artifacts_to_add
            )
            print(f"Successfully inserted {len(artifacts_to_add)} artifacts into model_registry")
    else:
        print(f"Manifest not found at {manifest_path}, using fallback method...")
        # Fallback: Calculate checksums directly if manifest not available
        artifacts = [
            ('frontier_model_lgbm_faiss', 'v1.0', 'frontier_pipeline_v1.0.joblib'),
            ('frontier_calibration_set', 'v1.0', 'frontier_calibration_set_v1.0.parquet'),
            ('faiss_index', 'v1.0', 'faiss_index_v1.0.bin'),
            ('faiss_embedding_labels', 'v1.0', 'faiss_index_labels_v1.0.npy'),
            ('exit_model_mcc', 'v1.0', 'exit_pipeline_v1.0.joblib'),
        ]
        
        rows = []
        for name, version, filename in artifacts:
            filepath = os.path.join(model_dir, filename)
            if os.path.exists(filepath):
                print(f"  - Found {filename}, calculating checksum...")
                rows.append({
                    'artifact_name': name,
                    'artifact_version': version,
                    'file_path': filename,
                    'file_checksum_sha256': calculate_sha256(filepath),
                    'created_at': datetime.utcnow(),
                    'updated_at': datetime.utcnow()
                })
            else:
                print(f"  - Warning: {filename} not found at {filepath}")
        
        if rows:
            op.bulk_insert(
                sa.table('model_registry',
                    sa.column('artifact_name', sa.String),
                    sa.column('artifact_version', sa.String),
                    sa.column('file_path', sa.Text),
                    sa.column('file_checksum_sha256', sa.String),
                    sa.column('created_at', sa.DateTime),
                    sa.column('updated_at', sa.DateTime)
                ),
                rows
            )
            print(f"Successfully inserted {len(rows)} artifacts into model_registry")
        else:
            print("Warning: No artifact files found to insert")

def downgrade():
    """Remove calibration artifacts from model registry."""
    print("Removing calibration artifacts from model_registry...")
    op.execute("""
        DELETE FROM model_registry 
        WHERE artifact_name IN (
            'frontier_model_lgbm_faiss',
            'frontier_calibration_set',
            'faiss_index',
            'faiss_embedding_labels',
            'exit_model_mcc'
        ) AND artifact_version = 'v1.0'
    """)
    print("Calibration artifacts removed from model_registry")