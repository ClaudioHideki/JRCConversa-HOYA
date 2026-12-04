class CreateJrcHoyaTvConnections < ActiveRecord::Migration[7.1]
  def change
    create_table :jrc_hoya_tv_connections do |t|
      t.references :account, null: false, foreign_key: true, index: { unique: true }
      t.text :credentials, null: false
      t.jsonb :settings, null: false, default: {}
      t.timestamps
    end
  end
end
